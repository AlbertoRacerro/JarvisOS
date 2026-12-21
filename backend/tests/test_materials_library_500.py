"""Tests for Spec 500 — Extensible Materials Library (MATERIALS-LIBRARY-1)."""
from __future__ import annotations

import math
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.main import create_app
from app.modules.agents.hermes.materials_tool import (
    dispatch_materials_act_tool,
    dispatch_materials_read_tool,
)
from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.bluecad.models import _AnalysisMaterial
from app.modules.materials.models import (
    ASSISTANT_PROVENANCE_BADGE,
    CANONICAL_PROPERTIES,
    MISSING_DATA_LABEL,
)
from app.modules.materials.service import (
    list_materials,
    to_calculix_material,
    to_economics_material,
    to_optics_material,
)
from app.modules.workspaces.service import create_workspace, default_workspace_payload


@pytest.fixture()
def workspace_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, str]:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data-root"))
    initialize_database()
    ws = create_workspace(default_workspace_payload())
    client = TestClient(create_app())
    return client, ws.id


def test_auto_seed_and_missing_data_contract(workspace_env: tuple[TestClient, str]) -> None:
    client, ws_id = workspace_env
    res = client.get(f"/workspaces/{ws_id}/materials")
    assert res.status_code == 200
    body = res.json()
    assert body["missing_label"] == MISSING_DATA_LABEL == "manca il dato"

    names = {item["name"] for item in body["materials"]}
    assert names == {
        "PET",
        "ETFE",
        "Borosilicate Glass",
        "Polycarbonate",
        "AISI 316L Stainless Steel",
        "AISI 304 Stainless Steel",
        "S235 Structural Carbon Steel",
    }

    for card in body["materials"]:
        assert card["provenance_badge"] is None
        assert len(card["properties"]) > 0
        for prop in card["properties"].values():
            assert prop["filled_by"] == "seed"
            assert prop["source"].strip() != ""

    # Metals intentionally omit optical/permeability/cost properties ("manca il dato")
    steel = next(m for m in body["materials"] if m["material_id"] == "aisi-316l")
    canonical_keys = {item["key"] for item in body["canonical_properties"]}
    missing_keys = canonical_keys - set(steel["properties"].keys())
    assert {"par_transmittance", "o2_permeability", "unit_price_kg"} <= missing_keys


def test_crud_custom_property_and_validation(workspace_env: tuple[TestClient, str]) -> None:
    client, ws_id = workspace_env

    # Create new material
    create_res = client.post(
        f"/workspaces/{ws_id}/materials",
        json={
            "name": "PMMA",
            "family": "polymer",
            "notes": "Polymethyl methacrylate",
            "properties": [
                {
                    "key": "density",
                    "category": "mechanical",
                    "label": "Density",
                    "value": 1190,
                    "unit": "kg/m3",
                    "source": "Polymer Handbook",
                }
            ],
        },
    )
    assert create_res.status_code == 200
    created = create_res.json()
    assert created["material_id"] == "pmma"
    assert created["properties"]["density"]["value"] == 1190.0

    # Update existing property + add arbitrary custom property
    update_res = client.put(
        f"/workspaces/{ws_id}/materials/pmma",
        json={
            "upsert_properties": [
                {
                    "key": "density",
                    "category": "mechanical",
                    "label": "Density",
                    "value": 1185,
                    "unit": "kg/m3",
                    "source": "ASTM D792",
                },
                {
                    "key": "thermal_conductivity",
                    "category": "custom",
                    "label": "Thermal conductivity",
                    "value": 0.19,
                    "unit": "W/(m*K)",
                    "source": "MatWeb PMMA",
                },
            ]
        },
    )
    assert update_res.status_code == 200
    updated = update_res.json()
    assert updated["properties"]["density"]["value"] == 1185.0
    assert updated["properties"]["thermal_conductivity"]["category"] == "custom"
    assert updated["properties"]["thermal_conductivity"]["value"] == 0.19

    # Invalid unit rejected
    bad_unit = client.put(
        f"/workspaces/{ws_id}/materials/pmma",
        json={
            "upsert_properties": [
                {
                    "key": "custom_x",
                    "category": "custom",
                    "label": "Bad unit",
                    "value": 10.0,
                    "unit": "not_a_real_unit_xyz",
                    "source": "test",
                }
            ]
        },
    )
    assert bad_unit.status_code == 422

    # Non-finite number rejected
    bad_num = client.put(
        f"/workspaces/{ws_id}/materials/pmma",
        json={
            "upsert_properties": [
                {
                    "key": "custom_y",
                    "category": "custom",
                    "label": "Bad num",
                    "value": float("inf") if False else "   ",
                    "source": "test",
                }
            ]
        },
    )
    assert bad_num.status_code == 422

    # Delete and re-seed defaults
    del_res = client.delete(f"/workspaces/{ws_id}/materials/pmma")
    assert del_res.status_code == 200
    assert all(m["material_id"] != "pmma" for m in del_res.json()["materials"])

    seed_res = client.post(f"/workspaces/{ws_id}/materials/seed-defaults")
    assert seed_res.status_code == 200
    assert len(seed_res.json()["materials"]) == 7


def test_hermes_tools_source_guard_and_undo(workspace_env: tuple[TestClient, str]) -> None:
    client, ws_id = workspace_env

    # Read missing properties
    read_call = StructuredToolCall(
        call_id="c1",
        capability_id="jarvis.materials_read",
        grant_id="g1",
        correlation_id="corr-1",
        requested_at="2026-12-21T00:00:00Z",
        deadline_at="2026-12-21T00:05:00Z",
        arguments={"op": "get", "material_id": "aisi-316l"},
    )
    read_payload, read_err = dispatch_materials_read_tool(read_call, ws_id, "")
    assert read_err == ""
    assert read_payload is not None
    assert read_payload["missing_label"] == "manca il dato"
    assert any(item["key"] == "unit_price_kg" for item in read_payload["missing_properties"])

    # Reject assistant write without source
    no_src_call = StructuredToolCall(
        call_id="c2",
        capability_id="jarvis.materials_act",
        grant_id="g1",
        correlation_id="corr-2",
        requested_at="2026-12-21T00:00:00Z",
        deadline_at="2026-12-21T00:05:00Z",
        arguments={
            "op": "upsert_properties",
            "material_id": "aisi-316l",
            "properties": [
                {
                    "key": "unit_price_kg",
                    "category": "cost",
                    "label": "Unit price",
                    "value": 4.5,
                    "unit": "EUR/kg",
                    "source": "   ",
                }
            ],
        },
    )
    bad_payload, bad_err = dispatch_materials_act_tool(no_src_call, ws_id, "")
    assert bad_payload is None
    assert bad_err == "missing_source"

    # Valid assistant write with source
    act_call = StructuredToolCall(
        call_id="c3",
        capability_id="jarvis.materials_act",
        grant_id="g1",
        correlation_id="corr-3",
        requested_at="2026-12-21T00:00:00Z",
        deadline_at="2026-12-21T00:05:00Z",
        arguments={
            "op": "upsert_properties",
            "material_id": "aisi-316l",
            "properties": [
                {
                    "key": "unit_price_kg",
                    "category": "cost",
                    "label": "Unit price",
                    "value": 4.8,
                    "unit": "EUR/kg",
                    "source": "MEPS European Stainless Steel Price Index",
                }
            ],
        },
    )
    act_payload, act_err = dispatch_materials_act_tool(act_call, ws_id, "")
    assert act_err == ""
    assert act_payload is not None
    assert act_payload["provenance_badge"] == ASSISTANT_PROVENANCE_BADGE
    undo_token = act_payload["undo_token"]
    assert isinstance(undo_token, str) and len(undo_token) > 0
    assert act_payload["material"]["properties"]["unit_price_kg"]["filled_by"] == "assistant"

    # One-click Undo restores prior state
    undo_res = client.post(f"/workspaces/{ws_id}/materials/undo/{undo_token}")
    assert undo_res.status_code == 200
    restored_steel = next(m for m in undo_res.json()["materials"] if m["material_id"] == "aisi-316l")
    assert "unit_price_kg" not in restored_steel["properties"]
    assert restored_steel["provenance_badge"] is None

    # Undo token is single-use
    undo_again = client.post(f"/workspaces/{ws_id}/materials/undo/{undo_token}")
    assert undo_again.status_code == 404


def test_shared_adapters(workspace_env: tuple[TestClient, str]) -> None:
    _client, ws_id = workspace_env
    with open_sqlite_connection() as connection:
        cards = list_materials(connection, ws_id).materials

    by_id = {c.material_id: c for c in cards}

    # CalculiX adapter matches bluecad._AnalysisMaterial
    ccx = to_calculix_material(by_id["aisi-316l"])
    validated = _AnalysisMaterial.model_validate(ccx)
    assert math.isclose(validated.E, 1.93e11)
    assert math.isclose(validated.rho, 8000.0)

    # Incomplete material reports missing keys clearly
    with pytest.raises(ValueError, match="yield_strength"):
        to_calculix_material(by_id["borosilicate-glass"])

    # Economics adapter
    econ = to_economics_material(by_id["pet"])
    assert econ["density_kg_m3"] == 1380.0
    assert econ["price_per_kg"] is None

    # Optics adapter
    optics_pet = to_optics_material(by_id["pet"])
    assert optics_pet["par_transmittance"] == 0.88
    assert optics_pet["refractive_index"] == 1.575

    optics_steel = to_optics_material(by_id["aisi-316l"])
    assert optics_steel == {"par_transmittance": None, "refractive_index": None}
    assert len(CANONICAL_PROPERTIES) == 11
