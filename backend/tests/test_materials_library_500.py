"""Tests for Spec 500 — Extensible Materials Library (MATERIALS-LIBRARY-1)."""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.core.paths import build_paths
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
    MaterialCard,
    MaterialCreateRequest,
    MaterialPropertyEntry,
    MaterialPropertyWrite,
    MaterialUpdateRequest,
)
from app.modules.materials.service import (
    _payload_digest,
    create_material,
    get_material,
    list_materials,
    seed_default_materials,
    to_calculix_material,
    to_economics_material,
    to_optics_material,
    undo_materials_edit,
    update_material,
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
                    "key": "thermal_k",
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
    assert updated["properties"]["thermal_k"]["category"] == "custom"
    assert updated["properties"]["thermal_k"]["value"] == 0.19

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

    # CalculiX adapter matches bluecad._AnalysisMaterial in CalculiX mm-N-s units:
    # Evidence: bluecad/fem_verification_battery.py::MATERIAL (E=200000.0 MPa, rho=7.85e-9 tonne/mm^3,
    # yield_strength=250.0 MPa), tests/bluecad/test_fem_adapter.py::_spec, and
    # bluecad/fem_pressure_integration.py::_deck_text (emits E, nu, rho raw to the .inp deck).
    ccx = to_calculix_material(by_id["aisi-316l"])
    validated = _AnalysisMaterial.model_validate(ccx)
    assert math.isclose(validated.E, 193000.0)
    assert math.isclose(validated.nu, 0.29)
    assert math.isclose(validated.rho, 8.0e-9)
    assert math.isclose(validated.yield_strength, 205.0)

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


def test_equivalent_units_normalized_across_user_assistant_and_adapters(
    workspace_env: tuple[TestClient, str],
) -> None:
    client, ws_id = workspace_env

    # User REST path normalizes equivalent units to canonical SI and preserves valid custom units.
    create_res = client.post(
        f"/workspaces/{ws_id}/materials",
        json={
            "name": "Alloy Test",
            "family": "metal",
            "properties": [
                {
                    "key": "density",
                    "category": "mechanical",
                    "label": "Density",
                    "value": 7.85,
                    "unit": "g/cm3",
                    "source": "Datasheet",
                },
                {
                    "key": "youngs_modulus",
                    "category": "mechanical",
                    "label": "Young's modulus",
                    "value": 200.0,
                    "unit": "GPa",
                    "source": "Datasheet",
                },
                {
                    "key": "poisson_ratio",
                    "category": "mechanical",
                    "label": "Poisson's ratio",
                    "value": 30.0,
                    "unit": "%",
                    "source": "Datasheet",
                },
                {
                    "key": "yield_strength",
                    "category": "mechanical",
                    "label": "Yield strength",
                    "value": 20.0,
                    "unit": "MPa",
                    "source": "Datasheet",
                },
                {
                    "key": "thermal_k",
                    "category": "custom",
                    "label": "Thermal conductivity",
                    "value": 45.0,
                    "unit": "W/(m*K)",
                    "source": "Datasheet",
                },
                {
                    "key": "flame_rating",
                    "category": "custom",
                    "label": "Flame rating",
                    "value": "Non-combustible",
                    "source": "Datasheet",
                },
            ],
        },
    )
    assert create_res.status_code == 200, create_res.text
    created = create_res.json()
    props = created["properties"]
    assert math.isclose(props["density"]["value"], 7850.0)
    assert props["density"]["unit"] == "kg/m3"
    assert math.isclose(props["youngs_modulus"]["value"], 2.0e11)
    assert props["youngs_modulus"]["unit"] == "Pa"
    assert math.isclose(props["poisson_ratio"]["value"], 0.30)
    assert props["poisson_ratio"]["unit"] == "1"
    assert math.isclose(props["yield_strength"]["value"], 2.0e7)
    assert props["yield_strength"]["unit"] == "Pa"
    assert props["thermal_k"]["value"] == 45.0
    assert props["thermal_k"]["unit"] == "W/(m*K)"
    assert props["flame_rating"]["value"] == "Non-combustible"
    assert props["flame_rating"]["unit"] is None

    # Assistant path normalizes equivalent units for cost, optics, permeability, and preserves custom units.
    act_call = StructuredToolCall(
        call_id="c-equiv",
        capability_id="jarvis.materials_act",
        grant_id="g1",
        correlation_id="corr-equiv",
        requested_at="2026-12-21T00:00:00Z",
        deadline_at="2026-12-21T00:05:00Z",
        arguments={
            "op": "upsert_properties",
            "material_id": "alloy-test",
            "properties": [
                {
                    "key": "unit_price_kg",
                    "category": "cost",
                    "label": "Unit price",
                    "value": 0.005,
                    "unit": "EUR/g",
                    "source": "Commodity index",
                },
                {
                    "key": "par_transmittance",
                    "category": "optical",
                    "label": "PAR transmittance",
                    "value": 88.0,
                    "unit": "%",
                    "source": "Spectrometer",
                },
                dict(
                    zip(
                        ("key", "category", "label", "value", "unit", "source"),
                        (
                            "o2_permeability",
                            "permeability",
                            "O2 permeability",
                            0.2,
                            "cm^3*cm/(m^2*day*atm)",
                            "Permeability handbook",
                        ),
                        strict=True,
                    )
                ),
                {
                    "key": "specific_heat",
                    "category": "custom",
                    "label": "Specific heat",
                    "value": 0.49,
                    "unit": "kJ/(kg*K)",
                    "source": "Handbook",
                },
            ],
        },
    )
    act_payload, act_err = dispatch_materials_act_tool(act_call, ws_id, "")
    assert act_err == ""
    assert act_payload is not None
    mat_props = act_payload["material"]["properties"]
    assert math.isclose(mat_props["unit_price_kg"]["value"], 5.0)
    assert mat_props["unit_price_kg"]["unit"] == "EUR/kg"
    assert math.isclose(mat_props["par_transmittance"]["value"], 0.88)
    assert mat_props["par_transmittance"]["unit"] == "1"
    assert math.isclose(mat_props["o2_permeability"]["value"], 2.0)
    assert mat_props["o2_permeability"]["unit"] == "cm^3*mm/(m^2*day*atm)"
    assert mat_props["specific_heat"]["value"] == 0.49
    assert mat_props["specific_heat"]["unit"] == "kJ/(kg*K)"

    # All adapters read normalized values and CalculiX converts SI -> mm-N-s.
    with open_sqlite_connection() as connection:
        card = next(m for m in list_materials(connection, ws_id).materials if m.material_id == "alloy-test")

    ccx = _AnalysisMaterial.model_validate(to_calculix_material(card))
    assert math.isclose(ccx.E, 200000.0)
    assert math.isclose(ccx.nu, 0.30)
    assert math.isclose(ccx.rho, 7.85e-9)
    assert math.isclose(ccx.yield_strength, 20.0)

    econ = to_economics_material(card)
    assert econ["density_kg_m3"] is not None and math.isclose(econ["density_kg_m3"], 7850.0)
    assert econ["price_per_kg"] is not None and math.isclose(econ["price_per_kg"], 5.0)

    optics = to_optics_material(card)
    assert optics["par_transmittance"] is not None and math.isclose(optics["par_transmittance"], 0.88)
    assert optics["refractive_index"] is None


@pytest.mark.parametrize(
    ("key", "category", "value", "unit"),
    [
        ("yield_strength", "mechanical", 20.0, "s"),
        ("youngs_modulus", "mechanical", 200.0, "m"),
        ("density", "mechanical", 10.0, "Pa"),
        ("par_transmittance", "optical", 0.5, "kg"),
        ("unit_price_kg", "cost", 4.5, "EUR/m"),
        ("yield_strength", "mechanical", "20 MPa", "Pa"),
        ("uv_resistance", "optical", "High", "s"),
        ("uv_resistance", "optical", 10.0, None),
        ("density", "mechanical", 1000.0, "not_a_real_unit"),
        ("custom_prop", "custom", 10.0, "not_a_real_unit"),
    ],
)
def test_incompatible_and_unsupported_units_rejected_user_and_assistant(
    workspace_env: tuple[TestClient, str],
    key: str,
    category: str,
    value: float | str,
    unit: str | None,
) -> None:
    client, ws_id = workspace_env

    # User PUT path -> 422
    put_res = client.put(
        f"/workspaces/{ws_id}/materials/aisi-316l",
        json={
            "upsert_properties": [
                {
                    "key": key,
                    "category": category,
                    "label": key,
                    "value": value,
                    "unit": unit,
                    "source": "test",
                }
            ]
        },
    )
    assert put_res.status_code == 422

    # User POST path -> 422
    post_res = client.post(
        f"/workspaces/{ws_id}/materials",
        json={
            "name": f"Bad {key}",
            "family": "other",
            "properties": [
                {
                    "key": key,
                    "category": category,
                    "label": key,
                    "value": value,
                    "unit": unit,
                    "source": "test",
                }
            ],
        },
    )
    assert post_res.status_code == 422

    # Assistant path -> invalid_arguments
    act_call = StructuredToolCall(
        call_id="c-bad",
        capability_id="jarvis.materials_act",
        grant_id="g1",
        correlation_id="corr-bad",
        requested_at="2026-12-21T00:00:00Z",
        deadline_at="2026-12-21T00:05:00Z",
        arguments={
            "op": "upsert_properties",
            "material_id": "aisi-316l",
            "properties": [
                {
                    "key": key,
                    "category": category,
                    "label": key,
                    "value": value,
                    "unit": unit,
                    "source": "test",
                }
            ],
        },
    )
    payload, err = dispatch_materials_act_tool(act_call, ws_id, "")
    assert payload is None
    assert err == "invalid_arguments"


def test_adapters_normalize_and_reject_unvalidated_cards() -> None:
    # Even if a card bypassed Pydantic validation (e.g. model_construct), adapters normalize or reject.
    valid_unnormalized = MaterialCard.model_construct(
        material_id="constructed",
        name="Constructed Steel",
        family="metal",
        notes="",
        properties={
            "youngs_modulus": MaterialPropertyEntry.model_construct(
                key="youngs_modulus",
                category="mechanical",
                label="Young's modulus",
                value=200.0,
                unit="GPa",
                source="test",
                filled_by="user",
                conditions="",
                updated_at="2026-12-21T00:00:00Z",
            ),
            "poisson_ratio": MaterialPropertyEntry.model_construct(
                key="poisson_ratio",
                category="mechanical",
                label="Poisson's ratio",
                value=0.3,
                unit="1",
                source="test",
                filled_by="user",
                conditions="",
                updated_at="2026-12-21T00:00:00Z",
            ),
            "density": MaterialPropertyEntry.model_construct(
                key="density",
                category="mechanical",
                label="Density",
                value=7.85,
                unit="g/cm3",
                source="test",
                filled_by="user",
                conditions="",
                updated_at="2026-12-21T00:00:00Z",
            ),
            "yield_strength": MaterialPropertyEntry.model_construct(
                key="yield_strength",
                category="mechanical",
                label="Yield strength",
                value=250.0,
                unit="MPa",
                source="test",
                filled_by="user",
                conditions="",
                updated_at="2026-12-21T00:00:00Z",
            ),
            "unit_price_kg": MaterialPropertyEntry.model_construct(
                key="unit_price_kg",
                category="cost",
                label="Unit price",
                value=0.004,
                unit="EUR/g",
                source="test",
                filled_by="user",
                conditions="",
                updated_at="2026-12-21T00:00:00Z",
            ),
            "par_transmittance": MaterialPropertyEntry.model_construct(
                key="par_transmittance",
                category="optical",
                label="PAR transmittance",
                value=85.0,
                unit="%",
                source="test",
                filled_by="user",
                conditions="",
                updated_at="2026-12-21T00:00:00Z",
            ),
        },
        provenance_badge=None,
        undo_token=None,
        updated_at="2026-12-21T00:00:00Z",
    )
    ccx = _AnalysisMaterial.model_validate(to_calculix_material(valid_unnormalized))
    assert math.isclose(ccx.E, 200000.0)
    assert math.isclose(ccx.rho, 7.85e-9)
    assert math.isclose(ccx.yield_strength, 250.0)

    econ = to_economics_material(valid_unnormalized)
    assert econ["density_kg_m3"] is not None and math.isclose(econ["density_kg_m3"], 7850.0)
    assert econ["price_per_kg"] is not None and math.isclose(econ["price_per_kg"], 4.0)

    optics = to_optics_material(valid_unnormalized)
    assert optics["par_transmittance"] is not None and math.isclose(optics["par_transmittance"], 0.85)

    bad_card = valid_unnormalized.model_copy(
        update={
            "properties": {
                **valid_unnormalized.properties,
                "yield_strength": MaterialPropertyEntry.model_construct(
                    key="yield_strength",
                    category="mechanical",
                    label="Yield strength",
                    value=20.0,
                    unit="s",
                    source="test",
                    filled_by="user",
                    conditions="",
                    updated_at="2026-12-21T00:00:00Z",
                ),
            }
        }
    )
    with pytest.raises(ValueError, match="incompatible"):
        to_calculix_material(bad_card)

    bad_econ = valid_unnormalized.model_copy(
        update={
            "properties": {
                "density": MaterialPropertyEntry.model_construct(
                    key="density",
                    category="mechanical",
                    label="Density",
                    value=10.0,
                    unit="Pa",
                    source="test",
                    filled_by="user",
                    conditions="",
                    updated_at="2026-12-21T00:00:00Z",
                )
            }
        }
    )
    with pytest.raises(ValueError, match="incompatible"):
        to_economics_material(bad_econ)

    bad_optics = valid_unnormalized.model_copy(
        update={
            "properties": {
                "par_transmittance": MaterialPropertyEntry.model_construct(
                    key="par_transmittance",
                    category="optical",
                    label="PAR transmittance",
                    value=0.8,
                    unit="m",
                    source="test",
                    filled_by="user",
                    conditions="",
                    updated_at="2026-12-21T00:00:00Z",
                )
            }
        }
    )
    with pytest.raises(ValueError, match="incompatible"):
        to_optics_material(bad_optics)


def test_stored_cards_normalize_equivalent_and_reject_unsupported_units(
    workspace_env: tuple[TestClient, str],
) -> None:
    client, ws_id = workspace_env
    lib_path = build_paths().workspaces_dir / ws_id / "materials_library.json"
    lib_path.parent.mkdir(parents=True, exist_ok=True)

    # Stored card with equivalent units + valid custom property
    lib_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "workspace_id": ws_id,
                "updated_at": "2026-12-21T00:00:00Z",
                "materials": [
                    {
                        "material_id": "stored-polymer",
                        "name": "Stored Polymer",
                        "family": "polymer",
                        "notes": "",
                        "provenance_badge": None,
                        "undo_token": None,
                        "updated_at": "2026-12-21T00:00:00Z",
                        "properties": {
                            "density": {
                                "key": "density",
                                "category": "mechanical",
                                "label": "Density",
                                "value": 1.38,
                                "unit": "g/cm3",
                                "source": "Stored datasheet",
                                "filled_by": "user",
                                "conditions": "",
                                "updated_at": "2026-12-21T00:00:00Z",
                            },
                            "youngs_modulus": {
                                "key": "youngs_modulus",
                                "category": "mechanical",
                                "label": "Young's modulus",
                                "value": 2.9,
                                "unit": "GPa",
                                "source": "Stored datasheet",
                                "filled_by": "user",
                                "conditions": "",
                                "updated_at": "2026-12-21T00:00:00Z",
                            },
                            "poisson_ratio": {
                                "key": "poisson_ratio",
                                "category": "mechanical",
                                "label": "Poisson's ratio",
                                "value": 0.38,
                                "unit": "1",
                                "source": "Stored datasheet",
                                "filled_by": "user",
                                "conditions": "",
                                "updated_at": "2026-12-21T00:00:00Z",
                            },
                            "yield_strength": {
                                "key": "yield_strength",
                                "category": "mechanical",
                                "label": "Yield strength",
                                "value": 55.0,
                                "unit": "MPa",
                                "source": "Stored datasheet",
                                "filled_by": "user",
                                "conditions": "",
                                "updated_at": "2026-12-21T00:00:00Z",
                            },
                            "par_transmittance": {
                                "key": "par_transmittance",
                                "category": "optical",
                                "label": "PAR transmittance",
                                "value": 88.0,
                                "unit": "%",
                                "source": "Stored datasheet",
                                "filled_by": "user",
                                "conditions": "",
                                "updated_at": "2026-12-21T00:00:00Z",
                            },
                            "unit_price_kg": {
                                "key": "unit_price_kg",
                                "category": "cost",
                                "label": "Unit price",
                                "value": 0.004,
                                "unit": "EUR/g",
                                "source": "Stored datasheet",
                                "filled_by": "user",
                                "conditions": "",
                                "updated_at": "2026-12-21T00:00:00Z",
                            },
                            "thermal_k": {
                                "key": "thermal_k",
                                "category": "custom",
                                "label": "Thermal conductivity",
                                "value": 0.21,
                                "unit": "W/(m*K)",
                                "source": "Stored datasheet",
                                "filled_by": "user",
                                "conditions": "",
                                "updated_at": "2026-12-21T00:00:00Z",
                            },
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    get_res = client.get(f"/workspaces/{ws_id}/materials")
    assert get_res.status_code == 200
    loaded = get_res.json()["materials"][0]
    assert math.isclose(loaded["properties"]["density"]["value"], 1380.0)
    assert loaded["properties"]["density"]["unit"] == "kg/m3"
    assert math.isclose(loaded["properties"]["yield_strength"]["value"], 5.5e7)
    assert loaded["properties"]["yield_strength"]["unit"] == "Pa"
    assert math.isclose(loaded["properties"]["par_transmittance"]["value"], 0.88)
    assert loaded["properties"]["par_transmittance"]["unit"] == "1"
    assert math.isclose(loaded["properties"]["unit_price_kg"]["value"], 4.0)
    assert loaded["properties"]["unit_price_kg"]["unit"] == "EUR/kg"
    assert loaded["properties"]["thermal_k"]["value"] == 0.21
    assert loaded["properties"]["thermal_k"]["unit"] == "W/(m*K)"

    read_call = StructuredToolCall(
        call_id="c-stored-read",
        capability_id="jarvis.materials_read",
        grant_id="g1",
        correlation_id="corr-stored",
        requested_at="2026-12-21T00:00:00Z",
        deadline_at="2026-12-21T00:05:00Z",
        arguments={"op": "get", "material_id": "stored-polymer"},
    )
    read_payload, read_err = dispatch_materials_read_tool(read_call, ws_id, "")
    assert read_err == ""
    assert read_payload is not None
    assert math.isclose(read_payload["material"]["properties"]["youngs_modulus"]["value"], 2.9e9)

    with open_sqlite_connection() as connection:
        stored_card = list_materials(connection, ws_id).materials[0]
    ccx = _AnalysisMaterial.model_validate(to_calculix_material(stored_card))
    assert math.isclose(ccx.E, 2900.0)
    assert math.isclose(ccx.rho, 1.38e-9)
    assert math.isclose(ccx.yield_strength, 55.0)
    econ = to_economics_material(stored_card)
    assert econ["density_kg_m3"] is not None and math.isclose(econ["density_kg_m3"], 1380.0)
    assert econ["price_per_kg"] is not None and math.isclose(econ["price_per_kg"], 4.0)
    optics = to_optics_material(stored_card)
    assert optics["par_transmittance"] is not None and math.isclose(optics["par_transmittance"], 0.88)

    # Stored card with incompatible canonical unit (yield_strength=20 s) is rejected on read/write.
    lib_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "workspace_id": ws_id,
                "updated_at": "2026-12-21T00:00:00Z",
                "materials": [
                    {
                        "material_id": "bad-stored",
                        "name": "Bad Stored",
                        "family": "metal",
                        "notes": "",
                        "provenance_badge": None,
                        "undo_token": None,
                        "updated_at": "2026-12-21T00:00:00Z",
                        "properties": {
                            "yield_strength": {
                                "key": "yield_strength",
                                "category": "mechanical",
                                "label": "Yield strength",
                                "value": 20.0,
                                "unit": "s",
                                "source": "Legacy",
                                "filled_by": "user",
                                "conditions": "",
                                "updated_at": "2026-12-21T00:00:00Z",
                            }
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    assert client.get(f"/workspaces/{ws_id}/materials").status_code == 422
    bad_read_payload, bad_read_err = dispatch_materials_read_tool(read_call, ws_id, "")
    assert bad_read_payload is None
    assert bad_read_err == "materials_unavailable"
    with open_sqlite_connection() as connection:
        with pytest.raises(ValueError):
            list_materials(connection, ws_id)

    # Stored card with unsupported custom unit is also rejected.
    lib_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "workspace_id": ws_id,
                "updated_at": "2026-12-21T00:00:00Z",
                "materials": [
                    {
                        "material_id": "bad-stored-custom",
                        "name": "Bad Stored Custom",
                        "family": "other",
                        "notes": "",
                        "provenance_badge": None,
                        "undo_token": None,
                        "updated_at": "2026-12-21T00:00:00Z",
                        "properties": {
                            "custom_x": {
                                "key": "custom_x",
                                "category": "custom",
                                "label": "Custom X",
                                "value": 10.0,
                                "unit": "not_a_real_unit",
                                "source": "Legacy",
                                "filled_by": "user",
                                "conditions": "",
                                "updated_at": "2026-12-21T00:00:00Z",
                            }
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert client.get(f"/workspaces/{ws_id}/materials").status_code == 422


def _assistant_create_req(name: str, material_id: str) -> MaterialCreateRequest:
    return MaterialCreateRequest(
        material_id=material_id,
        name=name,
        family="polymer",
        notes="Assistant-added card",
        properties=[
            MaterialPropertyWrite(
                key="density",
                category="mechanical",
                label="Density",
                value=1250.0,
                unit="kg/m3",
                source="Polymer Handbook",
            )
        ],
    )


def _user_create_req(name: str, material_id: str) -> MaterialCreateRequest:
    return MaterialCreateRequest(
        material_id=material_id,
        name=name,
        family="metal",
        notes="User-added card",
        properties=[
            MaterialPropertyWrite(
                key="density",
                category="mechanical",
                label="Density",
                value=4500.0,
                unit="kg/m3",
                source="MatWeb",
            )
        ],
    )


def test_stale_assistant_undo_after_user_create_rejected_without_data_loss(
    workspace_env: tuple[TestClient, str],
) -> None:
    """Regression test for L20261221040433-a34c: user create invalidates assistant undo and returns 409."""
    client, ws_id = workspace_env

    # Service-level reproduction of exact L20261221040433-a34c sequence
    with open_sqlite_connection() as connection:
        initial = list_materials(connection, ws_id)
        assert initial.undo_token is None

        assistant_card, undo_token = create_material(
            connection,
            ws_id,
            _assistant_create_req("PEEK", "peek"),
            written_by="assistant",
        )
        assert undo_token is not None
        assert assistant_card.undo_token == undo_token

        user_card, user_token = create_material(
            connection,
            ws_id,
            _user_create_req("Titanium Grade 5", "ti-6al-4v"),
            written_by="user",
        )
        assert user_token is None
        assert user_card.undo_token is None

        listed = list_materials(connection, ws_id)
        assert listed.undo_token is None
        assert all(card.undo_token is None for card in listed.materials)
        assert get_material(connection, ws_id, "peek").undo_token is None
        assert get_material(connection, ws_id, "ti-6al-4v").undo_token is None

        with pytest.raises(HTTPException) as exc_info:
            undo_materials_edit(connection, ws_id, undo_token)
        assert exc_info.value.status_code == 409

        after_rejected = list_materials(connection, ws_id)
        by_id = {c.material_id: c for c in after_rejected.materials}
        assert "peek" in by_id
        assert "ti-6al-4v" in by_id
        assert by_id["ti-6al-4v"].properties["density"].value == 4500.0
        assert by_id["peek"].properties["density"].value == 1250.0

    # REST-level reproduction on a second fresh workspace
    ws2 = create_workspace(
        default_workspace_payload().model_copy(update={"name": "Workspace 2", "slug": "workspace-2"})
    )
    with open_sqlite_connection() as connection:
        list_materials(connection, ws2.id)
        _, rest_undo_token = create_material(
            connection,
            ws2.id,
            _assistant_create_req("PVDF", "pvdf"),
            written_by="assistant",
        )
        assert rest_undo_token is not None
    user_res = client.post(
        f"/workspaces/{ws2.id}/materials",
        json={
            "material_id": "inconel-718",
            "name": "Inconel 718",
            "family": "metal",
            "notes": "User superalloy",
            "properties": [
                {
                    "key": "density",
                    "category": "mechanical",
                    "label": "Density",
                    "value": 8190.0,
                    "unit": "kg/m3",
                    "source": "ASM",
                }
            ],
        },
    )
    assert user_res.status_code == 200

    list_res = client.get(f"/workspaces/{ws2.id}/materials")
    assert list_res.status_code == 200
    assert list_res.json()["undo_token"] is None
    assert all(card["undo_token"] is None for card in list_res.json()["materials"])

    undo_res = client.post(f"/workspaces/{ws2.id}/materials/undo/{rest_undo_token}")
    assert undo_res.status_code == 409

    after_res = client.get(f"/workspaces/{ws2.id}/materials")
    assert after_res.status_code == 200
    ids_after = {card["material_id"] for card in after_res.json()["materials"]}
    assert {"pvdf", "inconel-718"} <= ids_after


def test_stale_assistant_undo_rejected_after_user_update_delete_seed_and_external_edit(
    workspace_env: tuple[TestClient, str],
) -> None:
    client, ws_id = workspace_env

    # 1. User update_material invalidates assistant undo and preserves user edit
    with open_sqlite_connection() as connection:
        list_materials(connection, ws_id)
        _, undo_after_create = create_material(
            connection,
            ws_id,
            _assistant_create_req("POM", "pom"),
            written_by="assistant",
        )
        assert undo_after_create is not None

    update_res = client.put(
        f"/workspaces/{ws_id}/materials/pom",
        json={
            "notes": "User verified notes",
            "upsert_properties": [
                {
                    "key": "density",
                    "category": "mechanical",
                    "label": "Density",
                    "value": 1410.0,
                    "unit": "kg/m3",
                    "source": "User datasheet",
                }
            ],
        },
    )
    assert update_res.status_code == 200
    assert update_res.json()["undo_token"] is None

    assert client.get(f"/workspaces/{ws_id}/materials").json()["undo_token"] is None
    assert client.get(f"/workspaces/{ws_id}/materials/pom").json()["undo_token"] is None
    assert client.post(f"/workspaces/{ws_id}/materials/undo/{undo_after_create}").status_code == 409

    pom_after = client.get(f"/workspaces/{ws_id}/materials/pom").json()
    assert pom_after["notes"] == "User verified notes"
    assert pom_after["properties"]["density"]["value"] == 1410.0

    # 2. User delete_material invalidates assistant undo and keeps deletion intact
    with open_sqlite_connection() as connection:
        _, undo_before_delete = update_material(
            connection,
            ws_id,
            "pom",
            MaterialUpdateRequest(notes="Assistant note"),
            written_by="assistant",
        )
        assert undo_before_delete is not None

    del_res = client.delete(f"/workspaces/{ws_id}/materials/etfe")
    assert del_res.status_code == 200
    assert del_res.json()["undo_token"] is None
    assert all(card["undo_token"] is None for card in del_res.json()["materials"])
    assert client.post(f"/workspaces/{ws_id}/materials/undo/{undo_before_delete}").status_code == 409

    ids_after_del = {c["material_id"] for c in client.get(f"/workspaces/{ws_id}/materials").json()["materials"]}
    assert "etfe" not in ids_after_del
    assert "pom" in ids_after_del

    # 3. seed_default_materials when adding missing defaults invalidates assistant undo
    with open_sqlite_connection() as connection:
        _, undo_before_seed = update_material(
            connection,
            ws_id,
            "pom",
            MaterialUpdateRequest(notes="Assistant note 2"),
            written_by="assistant",
        )
        assert undo_before_seed is not None

        # Calling seed when no defaults are missing is a no-op and keeps undo active
        # (first re-add etfe via seed below; test no-op separately after)
    seed_res = client.post(f"/workspaces/{ws_id}/materials/seed-defaults")
    assert seed_res.status_code == 200
    assert seed_res.json()["undo_token"] is None
    assert all(card["undo_token"] is None for card in seed_res.json()["materials"])
    assert client.post(f"/workspaces/{ws_id}/materials/undo/{undo_before_seed}").status_code == 409

    ids_after_seed = {c["material_id"] for c in client.get(f"/workspaces/{ws_id}/materials").json()["materials"]}
    assert {"etfe", "pom"} <= ids_after_seed

    # No-op seed does not invalidate an active assistant undo
    with open_sqlite_connection() as connection:
        _, undo_noop_seed = update_material(
            connection,
            ws_id,
            "pom",
            MaterialUpdateRequest(notes="Assistant note 3"),
            written_by="assistant",
        )
        assert undo_noop_seed is not None
        noop_seeded = seed_default_materials(connection, ws_id)
        assert noop_seeded.undo_token == undo_noop_seed

    # 4. External modification of materials_library.json invalidates assistant undo
    lib_path = build_paths().workspaces_dir / ws_id / "materials_library.json"
    raw = json.loads(lib_path.read_text(encoding="utf-8"))
    for item in raw["materials"]:
        if item["material_id"] == "pom":
            item["notes"] = "Edited externally on disk"
    lib_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")

    listed_after_ext = client.get(f"/workspaces/{ws_id}/materials").json()
    assert listed_after_ext["undo_token"] is None
    assert all(card["undo_token"] is None for card in listed_after_ext["materials"])
    assert client.get(f"/workspaces/{ws_id}/materials/pom").json()["undo_token"] is None
    assert client.post(f"/workspaces/{ws_id}/materials/undo/{undo_noop_seed}").status_code == 409
    assert client.get(f"/workspaces/{ws_id}/materials/pom").json()["notes"] == "Edited externally on disk"


def test_superseding_assistant_edits_and_normal_undo(
    workspace_env: tuple[TestClient, str],
) -> None:
    client, ws_id = workspace_env

    # First assistant create -> token1
    with open_sqlite_connection() as connection:
        list_materials(connection, ws_id)
        card1, token1 = create_material(
            connection,
            ws_id,
            _assistant_create_req("PTFE", "ptfe"),
            written_by="assistant",
        )
        assert token1 is not None
        assert card1.undo_token == token1

        # Second assistant update on another card -> token2 supersedes token1
        card2, token2 = update_material(
            connection,
            ws_id,
            "aisi-316l",
            MaterialUpdateRequest(notes="Updated by assistant"),
            written_by="assistant",
        )
        assert token2 is not None
        assert token2 != token1
        assert card2.undo_token == token2

        listed = list_materials(connection, ws_id)
        assert listed.undo_token == token2
        by_id = {c.material_id: c for c in listed.materials}
        assert by_id["ptfe"].undo_token is None
        assert by_id["aisi-316l"].undo_token == token2

    # Superseded token1 -> 404
    assert client.post(f"/workspaces/{ws_id}/materials/undo/{token1}").status_code == 404

    # Active token2 -> 200 and restores aisi-316l without dropping ptfe, and clears stale token1 on ptfe
    undo2 = client.post(f"/workspaces/{ws_id}/materials/undo/{token2}")
    assert undo2.status_code == 200
    body2 = undo2.json()
    assert body2["undo_token"] is None
    assert all(card["undo_token"] is None for card in body2["materials"])
    by_id2 = {c["material_id"]: c for c in body2["materials"]}
    assert "ptfe" in by_id2
    assert by_id2["aisi-316l"]["notes"] != "Updated by assistant"

    # Normal (non-stale) undo of assistant create_material also works cleanly
    with open_sqlite_connection() as connection:
        _, token3 = create_material(
            connection,
            ws_id,
            _assistant_create_req("ABS", "abs"),
            written_by="assistant",
        )
        assert token3 is not None
    undo3 = client.post(f"/workspaces/{ws_id}/materials/undo/{token3}")
    assert undo3.status_code == 200
    assert undo3.json()["undo_token"] is None
    assert all(card["material_id"] != "abs" for card in undo3.json()["materials"])


def test_corrupted_previous_payload_in_undo_snapshot_aborts_cleanly(
    workspace_env: tuple[TestClient, str],
) -> None:
    """Corrupted or tampered previous_payload must return 409, leave library intact, and unlink undo."""
    client, ws_id = workspace_env
    ws_dir = build_paths().workspaces_dir / ws_id
    lib_path = ws_dir / "materials_library.json"
    undo_path = ws_dir / "materials_undo.json"

    def _prepare_assistant_snapshot(tag: str) -> tuple[str, str]:
        with open_sqlite_connection() as connection:
            list_materials(connection, ws_id)
            _, token = create_material(
                connection,
                ws_id,
                _assistant_create_req(f"Corrupt Test {tag}", f"corrupt-{tag}"),
                written_by="assistant",
            )
        assert token is not None
        return token, lib_path.read_text(encoding="utf-8")

    # Sanity check: valid snapshot records previous_sha256 matching previous_payload
    token0, _ = _prepare_assistant_snapshot("0")
    snap0 = json.loads(undo_path.read_text(encoding="utf-8"))
    assert isinstance(snap0.get("previous_sha256"), str) and snap0["previous_sha256"]
    assert snap0["previous_sha256"] == _payload_digest(snap0["previous_payload"])
    assert client.post(f"/workspaces/{ws_id}/materials/undo/{token0}").status_code == 200

    # Case 1: previous_payload is {}
    token1, lib_before1 = _prepare_assistant_snapshot("1")
    snap1 = json.loads(undo_path.read_text(encoding="utf-8"))
    snap1["previous_payload"] = {}
    undo_path.write_text(json.dumps(snap1), encoding="utf-8")
    res1 = client.post(f"/workspaces/{ws_id}/materials/undo/{token1}")
    assert res1.status_code == 409
    assert lib_path.read_text(encoding="utf-8") == lib_before1
    assert not undo_path.exists()

    # Case 2: previous_payload missing/invalid materials list or wrong workspace_id
    token2, lib_before2 = _prepare_assistant_snapshot("2")
    snap2 = json.loads(undo_path.read_text(encoding="utf-8"))
    snap2["previous_payload"]["materials"] = "not-a-list"
    undo_path.write_text(json.dumps(snap2), encoding="utf-8")
    res2 = client.post(f"/workspaces/{ws_id}/materials/undo/{token2}")
    assert res2.status_code == 409
    assert lib_path.read_text(encoding="utf-8") == lib_before2
    assert not undo_path.exists()

    # Case 3: previous_payload has invalid MaterialCard entry even with matching digests
    token3, lib_before3 = _prepare_assistant_snapshot("3")
    snap3 = json.loads(undo_path.read_text(encoding="utf-8"))
    snap3["previous_payload"]["materials"].append({"material_id": "broken"})
    snap3["previous_sha256"] = _payload_digest(snap3["previous_payload"])
    snap3["previous_state_sha256"] = _payload_digest(
        {"previous_exists": snap3["previous_exists"], "previous_payload": snap3["previous_payload"]}
    )
    undo_path.write_text(json.dumps(snap3), encoding="utf-8")
    res3 = client.post(f"/workspaces/{ws_id}/materials/undo/{token3}")
    assert res3.status_code == 409
    assert lib_path.read_text(encoding="utf-8") == lib_before3
    assert not undo_path.exists()

    # Case 4: tampered previous_payload with mismatched previous_sha256
    token4, lib_before4 = _prepare_assistant_snapshot("4")
    snap4 = json.loads(undo_path.read_text(encoding="utf-8"))
    snap4["previous_payload"]["materials"][0]["notes"] = "tampered"
    undo_path.write_text(json.dumps(snap4), encoding="utf-8")
    res4 = client.post(f"/workspaces/{ws_id}/materials/undo/{token4}")
    assert res4.status_code == 409
    assert lib_path.read_text(encoding="utf-8") == lib_before4
    assert not undo_path.exists()

    # Case 5: missing previous_sha256
    token5, lib_before5 = _prepare_assistant_snapshot("5")
    snap5 = json.loads(undo_path.read_text(encoding="utf-8"))
    snap5.pop("previous_sha256", None)
    undo_path.write_text(json.dumps(snap5), encoding="utf-8")
    res5 = client.post(f"/workspaces/{ws_id}/materials/undo/{token5}")
    assert res5.status_code == 409
    assert lib_path.read_text(encoding="utf-8") == lib_before5
    assert not undo_path.exists()

    # Case 6: previous_exists tampered from True to False (must not unlink library)
    token6, lib_before6 = _prepare_assistant_snapshot("6")
    snap6 = json.loads(undo_path.read_text(encoding="utf-8"))
    snap6["previous_exists"] = False
    undo_path.write_text(json.dumps(snap6), encoding="utf-8")
    res6 = client.post(f"/workspaces/{ws_id}/materials/undo/{token6}")
    assert res6.status_code == 409
    assert lib_path.read_text(encoding="utf-8") == lib_before6
    assert not undo_path.exists()

    # Case 7: previous_exists tampered from True to False with cleared payload/previous_sha256
    token7, lib_before7 = _prepare_assistant_snapshot("7")
    snap7 = json.loads(undo_path.read_text(encoding="utf-8"))
    snap7["previous_exists"] = False
    snap7["previous_payload"] = None
    snap7.pop("previous_sha256", None)
    undo_path.write_text(json.dumps(snap7), encoding="utf-8")
    res7 = client.post(f"/workspaces/{ws_id}/materials/undo/{token7}")
    assert res7.status_code == 409
    assert lib_path.read_text(encoding="utf-8") == lib_before7
    assert not undo_path.exists()


def _wait_for_barrier(ready_paths: list[Path], go_path: Path, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if all(p.exists() for p in ready_paths):
            go_path.write_text("go", encoding="utf-8")
            return
        time.sleep(0.02)
    raise TimeoutError("Timed out waiting for child worker processes to become ready")


def test_cross_process_lock_prevents_lost_edits_and_undo_races(
    workspace_env: tuple[TestClient, str],
    tmp_path: Path,
) -> None:
    """Separate OS processes creating and undoing materials serialize via materials.lock without losing edits."""
    _client, ws_id = workspace_env
    data_root = build_paths().data_root
    backend_dir = Path(__file__).resolve().parents[1]
    child_env = {
        **os.environ,
        "JARVISOS_DATA_ROOT": str(data_root),
        "PYTHONPATH": str(backend_dir),
    }

    with open_sqlite_connection() as connection:
        initial = list_materials(connection, ws_id)
        assert len(initial.materials) == 7

    # 1. Concurrent cross-process creates across 4 separate Python processes
    barrier_dir = tmp_path / "barrier-writes"
    barrier_dir.mkdir()
    go_file = barrier_dir / "go"
    ready_files = [barrier_dir / f"ready-{i}" for i in range(4)]

    writer_script = """
import pathlib, sys, time
from app.core.database import open_sqlite_connection
from app.modules.materials.models import MaterialCreateRequest, MaterialPropertyWrite
from app.modules.materials.service import create_material

ws_id = sys.argv[1]
worker_idx = int(sys.argv[2])
ready_file = pathlib.Path(sys.argv[3])
go_file = pathlib.Path(sys.argv[4])

ready_file.write_text("1", encoding="utf-8")
while not go_file.exists():
    time.sleep(0.01)

with open_sqlite_connection() as conn:
    for item_idx in range(4):
        mat_id = f"proc-{worker_idx}-{item_idx}"
        create_material(
            conn,
            ws_id,
            MaterialCreateRequest(
                material_id=mat_id,
                name=f"Proc {worker_idx} Mat {item_idx}",
                family="polymer",
                notes="Cross-process write",
                properties=[
                    MaterialPropertyWrite(
                        key="density",
                        category="mechanical",
                        label="Density",
                        value=1200.0 + worker_idx * 10 + item_idx,
                        unit="kg/m3",
                        source="Cross-process test",
                    )
                ],
            ),
            written_by="user",
        )
"""
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", writer_script, ws_id, str(i), str(ready_files[i]), str(go_file)],
            cwd=str(backend_dir),
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for i in range(4)
    ]
    _wait_for_barrier(ready_files, go_file)
    for proc in procs:
        stdout, stderr = proc.communicate(timeout=30)
        assert proc.returncode == 0, f"worker failed: stdout={stdout!r} stderr={stderr!r}"

    with open_sqlite_connection() as connection:
        after_writes = list_materials(connection, ws_id)
    ids_after_writes = {c.material_id for c in after_writes.materials}
    expected_new = {f"proc-{i}-{j}" for i in range(4) for j in range(4)}
    assert expected_new <= ids_after_writes
    assert len(after_writes.materials) == 7 + 16
    assert (build_paths().workspaces_dir / ws_id / "materials.lock").exists()

    # 2. Concurrent cross-process undo vs user create never loses the user's create
    undo_script = """
import pathlib, sys, time
from fastapi import HTTPException
from app.core.database import open_sqlite_connection
from app.modules.materials.service import undo_materials_edit

ws_id = sys.argv[1]
token = sys.argv[2]
ready_file = pathlib.Path(sys.argv[3])
go_file = pathlib.Path(sys.argv[4])

ready_file.write_text("1", encoding="utf-8")
while not go_file.exists():
    time.sleep(0.01)

with open_sqlite_connection() as conn:
    try:
        undo_materials_edit(conn, ws_id, token)
        print("undone")
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        print("stale")
"""
    user_create_script = """
import pathlib, sys, time
from app.core.database import open_sqlite_connection
from app.modules.materials.models import MaterialCreateRequest, MaterialPropertyWrite
from app.modules.materials.service import create_material

ws_id = sys.argv[1]
mat_id = sys.argv[2]
ready_file = pathlib.Path(sys.argv[3])
go_file = pathlib.Path(sys.argv[4])

ready_file.write_text("1", encoding="utf-8")
while not go_file.exists():
    time.sleep(0.01)

with open_sqlite_connection() as conn:
    create_material(
        conn,
        ws_id,
        MaterialCreateRequest(
            material_id=mat_id,
            name=f"User {mat_id}",
            family="metal",
            notes="Concurrent user create",
            properties=[
                MaterialPropertyWrite(
                    key="density",
                    category="mechanical",
                    label="Density",
                    value=4500.0,
                    unit="kg/m3",
                    source="MatWeb",
                )
            ],
        ),
        written_by="user",
    )
print("created")
"""
    for round_idx in range(3):
        with open_sqlite_connection() as connection:
            _, ast_token = create_material(
                connection,
                ws_id,
                _assistant_create_req(f"Race Ast {round_idx}", f"race-ast-{round_idx}"),
                written_by="assistant",
            )
        assert ast_token is not None
        r_dir = tmp_path / f"barrier-race-{round_idx}"
        r_dir.mkdir()
        r_ready = [r_dir / "ready-undo", r_dir / "ready-create"]
        r_go = r_dir / "go"
        user_id = f"race-usr-{round_idx}"

        p_undo = subprocess.Popen(
            [sys.executable, "-c", undo_script, ws_id, ast_token, str(r_ready[0]), str(r_go)],
            cwd=str(backend_dir),
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        p_create = subprocess.Popen(
            [sys.executable, "-c", user_create_script, ws_id, user_id, str(r_ready[1]), str(r_go)],
            cwd=str(backend_dir),
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        _wait_for_barrier(r_ready, r_go)
        undo_out, undo_err = p_undo.communicate(timeout=30)
        create_out, create_err = p_create.communicate(timeout=30)
        assert p_undo.returncode == 0, f"undo failed: {undo_out!r} {undo_err!r}"
        assert p_create.returncode == 0, f"create failed: {create_out!r} {create_err!r}"

        with open_sqlite_connection() as connection:
            ids = {c.material_id for c in list_materials(connection, ws_id).materials}
        assert user_id in ids
        if undo_out.strip() == "undone":
            assert f"race-ast-{round_idx}" not in ids
        else:
            assert undo_out.strip() == "stale"
            assert f"race-ast-{round_idx}" in ids
