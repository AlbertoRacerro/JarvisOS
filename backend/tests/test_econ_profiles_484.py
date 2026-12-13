"""Offline tests for Spec 484 (ECON-PROFILES-1): V0 prototype vs V1 target should-cost on Design versions."""
from __future__ import annotations

import json
import math
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.bootstrap import initialize_storage
from app.core.database import initialize_database, open_sqlite_connection
from app.core.paths import build_paths
from app.main import create_app
from app.modules.agents.hermes.supervisor import dispatch_tool
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.ai.thread_service import _install_surface_grants, _turn_tools
from app.modules.economics.models import (
    CapexItem,
    CapexQuoteTier,
    EconomicsAssumptions,
    EconomicsModelInput,
    ProductionDrivers,
    ProvenancedDriver,
)
from app.modules.economics.service import evaluate_economics
from app.modules.workspace_actions.models import SurfaceBrief, SurfaceRef


@pytest.fixture
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data-root"))
    monkeypatch.delenv("JARVISOS_PACK_PATH", raising=False)
    initialize_storage()
    app = create_app()
    with TestClient(app) as client:
        yield client


def _make_call(
    *,
    capability_id: str,
    grant_id: str,
    workspace_id: str,
    thread_id: str,
    arguments: dict[str, object],
) -> StructuredToolCall:
    now = datetime.now(UTC)
    return StructuredToolCall(
        call_id=f"call-{uuid4().hex[:8]}",
        grant_id=grant_id,
        capability_id=capability_id,
        correlation_id="corr-484",
        session_ref=AgentSessionRef(
            jarvis_thread_id=thread_id,
            hermes_session_id="hermes-484",
            profile_id="isaac",
            workspace_id=workspace_id,
            generation=1,
            upstream_revision="test",
        ),
        arguments=arguments,
        requested_at=now,
        deadline_at=now + timedelta(minutes=10),
    )


def _seed_bluecad_manifest(
    conn: sqlite3.Connection,
    *,
    project_id: str,
    component_id: str,
    candidate_id: str,
    manifest_rel_path: str,
    total_volume_mm3: float,
    attempt_no: int = 1,
) -> None:
    now = "2026-12-13T10:00:00Z"
    root = build_paths().data_root
    manifest_file = root / manifest_rel_path
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.write_text(
        json.dumps({"assembly": {"total_volume_mm3": total_volume_mm3}}),
        encoding="utf-8",
    )
    cand_exists = conn.execute("SELECT 1 FROM bluecad_candidates WHERE id = ?", (candidate_id,)).fetchone()
    if cand_exists is None:
        conn.execute(
            "INSERT INTO bluecad_candidates (id, workspace_id, brief_text, brief_digest, status, loop_config_json, created_at, updated_at) "
            "VALUES (?, ?, 'brief', 'dig', 'completed', '{}', ?, ?)",
            (candidate_id, project_id, now, now),
        )
    art_id = f"art-{uuid4().hex[:8]}"
    att_id = f"att-{uuid4().hex[:8]}"
    conn.execute(
        "INSERT INTO artifacts (id, workspace_id, filename, stored_path, artifact_type, sha256, created_at) "
        "VALUES (?, ?, 'manifest.json', ?, 'bluecad_manifest', 'sha', ?)",
        (art_id, project_id, manifest_rel_path, now),
    )
    conn.execute(
        "INSERT INTO bluecad_attempts (id, candidate_id, attempt_no, route_class, proposal_outcome, build_outcome, manifest_artifact_id, started_at) "
        "VALUES (?, ?, ?, 'local', 'accepted', 'succeeded', ?, ?)",
        (att_id, candidate_id, attempt_no, art_id, now),
    )
    conn.execute(
        "INSERT OR REPLACE INTO design_component_geometry (component_id, candidate_id, source_draft_revision, updated_at) "
        "VALUES (?, ?, 'rev-1', ?)",
        (component_id, candidate_id, now),
    )


def test_legacy_upgrade_adds_profile_role_and_preserves_existing_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "legacy-root"))
    from app.core.config import get_settings

    get_settings.cache_clear()
    with open_sqlite_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE workspaces (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                slug TEXT NOT NULL UNIQUE,
                description TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE design_project_versions (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                data_workspace_id TEXT NOT NULL UNIQUE,
                parent_version_id TEXT,
                label TEXT NOT NULL,
                active INTEGER NOT NULL CHECK (active IN (0, 1)),
                created_at TEXT NOT NULL,
                source_mode TEXT
            );
            """
        )
        now = "2026-12-01T00:00:00Z"
        conn.execute(
            "INSERT INTO workspaces (id, name, slug, status, created_at, updated_at) VALUES ('ws-leg', 'Legacy', 'legacy', 'active', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO design_project_versions (id, project_id, data_workspace_id, parent_version_id, label, active, created_at, source_mode) "
            "VALUES ('ver-leg', 'ws-leg', 'ws-leg', NULL, 'V0 Legacy', 1, ?, 'empty')",
            (now,),
        )
        conn.commit()

    initialize_database()

    with open_sqlite_connection(read_only=True) as conn:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(design_project_versions)").fetchall()}
        assert "profile_role" in cols
        row = conn.execute(
            "SELECT id, label, profile_role FROM design_project_versions WHERE id = 'ver-leg'"
        ).fetchone()
        assert row is not None
        assert row["label"] == "V0 Legacy"
        assert row["profile_role"] is None
        mig = conn.execute(
            "SELECT migration_id FROM schema_migrations WHERE migration_id = '0046_econ_profiles'"
        ).fetchone()
        assert mig is not None


def test_version_profile_role_patch_partial_update_and_fork_economics_copy(
    isolated_client: TestClient,
) -> None:
    ws_resp = isolated_client.post("/workspaces", json={"name": "Role Fork Plant", "slug": "role-fork-plant"})
    assert ws_resp.status_code == 201
    project_id = ws_resp.json()["id"]

    v0_set = isolated_client.get(f"/workspaces/{project_id}/design-versions").json()
    v0_id = v0_set["active_version_id"]
    assert v0_set["versions"][0]["profile_role"] is None

    # Stale expected_active_version_id -> 409
    assert (
        isolated_client.patch(
            f"/workspaces/{project_id}/design-versions/{v0_id}",
            json={"expected_active_version_id": "wrong-id", "profile_role": "prototype"},
        ).status_code
        == 409
    )
    # Unknown version_id -> 404
    assert (
        isolated_client.patch(
            f"/workspaces/{project_id}/design-versions/unknown-ver",
            json={"expected_active_version_id": v0_id, "profile_role": "prototype"},
        ).status_code
        == 404
    )
    # Explicit label: null or whitespace -> 422
    assert (
        isolated_client.patch(
            f"/workspaces/{project_id}/design-versions/{v0_id}",
            json={"expected_active_version_id": v0_id, "label": None},
        ).status_code
        == 422
    )
    assert (
        isolated_client.patch(
            f"/workspaces/{project_id}/design-versions/{v0_id}",
            json={"expected_active_version_id": v0_id, "label": "   "},
        ).status_code
        == 422
    )

    # Set profile_role without touching label
    patch_role = isolated_client.patch(
        f"/workspaces/{project_id}/design-versions/{v0_id}",
        json={"expected_active_version_id": v0_id, "profile_role": "prototype"},
    )
    assert patch_role.status_code == 200
    v0_updated = patch_role.json()["versions"][0]
    assert v0_updated["profile_role"] == "prototype"
    orig_label = v0_updated["label"]

    # Update label without passing profile_role -> profile_role preserved
    patch_label = isolated_client.patch(
        f"/workspaces/{project_id}/design-versions/{v0_id}",
        json={"expected_active_version_id": v0_id, "label": "V0 Base"},
    )
    assert patch_label.status_code == 200
    assert patch_label.json()["versions"][0]["label"] == "V0 Base"
    assert patch_label.json()["versions"][0]["profile_role"] == "prototype"
    assert orig_label != "V0 Base"

    # Explicit null clears profile_role; set back to prototype afterwards
    patch_clear = isolated_client.patch(
        f"/workspaces/{project_id}/design-versions/{v0_id}",
        json={"expected_active_version_id": v0_id, "profile_role": None},
    )
    assert patch_clear.status_code == 200
    assert patch_clear.json()["versions"][0]["profile_role"] is None
    assert patch_clear.json()["versions"][0]["label"] == "V0 Base"
    isolated_client.patch(
        f"/workspaces/{project_id}/design-versions/{v0_id}",
        json={"expected_active_version_id": v0_id, "profile_role": "prototype"},
    )

    # Create a component on V0 and save an assistant-written economics model + undo snapshot
    comp = isolated_client.post(
        f"/workspaces/{project_id}/design-versions/{v0_id}/components",
        json={"name": "Reactor Body", "parent_id": None, "expected_active_version_id": v0_id},
    )
    assert comp.status_code == 201
    v0_comp_id = comp.json()["id"]

    worker = SimpleNamespace(live_grants={})
    brief = SurfaceBrief(
        surface="none", route_id="none", workspace_id=project_id,
        summary="none", text="none", digest="sha256:" + "0" * 64,
    )
    _install_surface_grants(worker, project_id, "thread-fork", SurfaceRef(route_id="none"), brief, question="costs")
    act_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.economics_act")
    res = dispatch_tool(
        _make_call(
            capability_id="jarvis.economics_act",
            grant_id=act_grant.grant_id,
            workspace_id=project_id,
            thread_id="thread-fork",
            arguments={
                "op": "upsert_capex_item",
                "item": {
                    "id": "rb-1",
                    "name": "Reactor Body",
                    "unit_cost": 1500.0,
                    "component_id": v0_comp_id,
                    "sourcing_kind": "3d_printed",
                },
            },
        ),
        live_grants=worker.live_grants,
    )
    assert res.status == "succeeded"
    assert build_paths().economics_model_file(project_id).with_name("economics_undo.json").is_file()

    # Fork into V1 with explicit profile_role="target"
    fork_resp = isolated_client.post(
        f"/workspaces/{project_id}/design-versions",
        json={
            "label": "V1 Target",
            "expected_active_version_id": v0_id,
            "mode": "fork",
            "profile_role": "target",
        },
    )
    assert fork_resp.status_code == 201
    v1_ver = next(v for v in fork_resp.json()["versions"] if v["id"] != v0_id)
    assert v1_ver["profile_role"] == "target"
    v1_id = v1_ver["id"]
    v1_ws = v1_ver["data_workspace_id"]

    v1_comps = isolated_client.get(f"/workspaces/{project_id}/design-versions/{v1_id}/components").json()
    assert len(v1_comps) == 1
    v1_comp_id = v1_comps[0]["id"]
    assert v1_comp_id != v0_comp_id

    # Copied model has remapped component_id, written_by="user", updated workspace_id, and NO economics_undo.json
    v1_econ = isolated_client.get(f"/workspaces/{v1_ws}/economics").json()
    assert v1_econ["written_by"] == "user"
    assert v1_econ["undo_token"] is None
    assert v1_econ["model"]["capex_items"][0]["component_id"] == v1_comp_id
    assert not build_paths().economics_model_file(v1_ws).with_name("economics_undo.json").is_file()
    raw_model = json.loads(build_paths().economics_model_file(v1_ws).read_text(encoding="utf-8"))
    assert raw_model["workspace_id"] == v1_ws

    # Fork without explicit profile_role defaults to None (does not inherit parent's prototype)
    fork_unlabeled = isolated_client.post(
        f"/workspaces/{project_id}/design-versions",
        json={"label": "Fork Unlabeled", "expected_active_version_id": v0_id, "mode": "fork"},
    )
    assert fork_unlabeled.status_code == 201
    unlabeled_ver = next(v for v in fork_unlabeled.json()["versions"] if v["label"] == "Fork Unlabeled")
    assert unlabeled_ver["profile_role"] is None

    # mode="empty" starts with no model.json
    empty_resp = isolated_client.post(
        f"/workspaces/{project_id}/design-versions",
        json={"label": "Empty V2", "expected_active_version_id": v0_id, "mode": "empty"},
    )
    assert empty_resp.status_code == 201
    empty_ver = next(v for v in empty_resp.json()["versions"] if v["label"] == "Empty V2")
    assert not build_paths().economics_model_file(empty_ver["data_workspace_id"]).is_file()


def test_volume_quotes_sourcing_kind_and_missing_tier_honesty() -> None:
    with pytest.raises(ValidationError):
        CapexQuoteTier(unit_cost=10.0, source="vendor", quote_date="2026-13-01")
    with pytest.raises(ValidationError):
        CapexQuoteTier(unit_cost=10.0, source="vendor", quote_date="20261201")
    with pytest.raises(ValidationError):
        CapexQuoteTier(unit_cost=math.nan, source="vendor")

    model = EconomicsModelInput(
        assumptions=EconomicsAssumptions(contingency_pct=0.0, periodic_maintenance_pct=0.0),
        capex_items=[
            CapexItem(
                id="c1",
                name="Injection Molded Frame",
                quantity=2,
                unit_cost=999.0,
                sourcing_kind="custom_fabricated",
                quote_1=CapexQuoteTier(unit_cost=500.0, source="ProtoShop", quote_date="2026-12-01"),
                quote_1k=CapexQuoteTier(unit_cost=120.0, source="MoldCo", quote_date="2026-12-05"),
                quote_10k=CapexQuoteTier(unit_cost=65.0, source="MoldCo", quote_date="2026-12-05"),
                active_volume_tier="10k",
            ),
            CapexItem(
                id="c2",
                name="Missing Tier Part",
                quantity=1,
                unit_cost=400.0,
                active_volume_tier="1k",
                quote_1=CapexQuoteTier(unit_cost=350.0, source="ProtoShop", quote_date="2026-12-01"),
            ),
        ],
    )
    ev = evaluate_economics(model)
    assert ev.capex_breakdown[0].sourcing_kind == "custom_fabricated"
    assert ev.capex_breakdown[0].active_volume_tier == "10k"
    assert ev.capex_breakdown[0].unit_cost == 65.0
    assert ev.capex_breakdown[0].purchased_cost == 130.0
    # Missing quote_1k must NOT fall back to quote_1 or unit_cost
    assert ev.capex_breakdown[1].unit_cost is None
    assert ev.capex_breakdown[1].missing_cost is True
    assert any(m.kind == "missing_capex_unit_cost" and m.item_id == "c2" for m in ev.missing_items)


def test_cad_raw_material_floor_manifest_override_and_fork_isolation(isolated_client: TestClient) -> None:
    ws_resp = isolated_client.post("/workspaces", json={"name": "CAD Floor", "slug": "cad-floor"})
    assert ws_resp.status_code == 201
    project_id = ws_resp.json()["id"]
    v0_set = isolated_client.get(f"/workspaces/{project_id}/design-versions").json()
    v0_id = v0_set["active_version_id"]

    c_cad = isolated_client.post(
        f"/workspaces/{project_id}/design-versions/{v0_id}/components",
        json={"name": "Housing", "parent_id": None, "expected_active_version_id": v0_id},
    ).json()["id"]
    c_no_cad = isolated_client.post(
        f"/workspaces/{project_id}/design-versions/{v0_id}/components",
        json={"name": "Gasket", "parent_id": None, "expected_active_version_id": v0_id},
    ).json()["id"]

    with open_sqlite_connection() as conn:
        # Older attempt (attempt_no=1) and newer attempt (attempt_no=2) -> latest must win
        _seed_bluecad_manifest(
            conn,
            project_id=project_id,
            component_id=c_cad,
            candidate_id="cand-housing",
            manifest_rel_path="artifacts/housing_v1/manifest.json",
            total_volume_mm3=500_000.0,
            attempt_no=1,
        )
        _seed_bluecad_manifest(
            conn,
            project_id=project_id,
            component_id=c_cad,
            candidate_id="cand-housing",
            manifest_rel_path="artifacts/housing_v2/manifest.json",
            total_volume_mm3=2_000_000.0,
            attempt_no=2,
        )
        conn.commit()

    # density = 1200 kg/m3, price = 4.0 EUR/kg, volume = 2,000,000 mm3 -> mass = 2.4 kg -> floor = 9.6 EUR/unit -> total (qty 2) = 19.2 EUR
    # Even when active_volume_tier has no quote (missing unit_cost), raw-material floor still computes!
    put_resp = isolated_client.put(
        f"/workspaces/{project_id}/economics",
        json={
            "capex_items": [
                {
                    "id": "item-cad",
                    "name": "Housing",
                    "quantity": 2,
                    "unit_cost": None,
                    "active_volume_tier": "10k",
                    "component_id": c_cad,
                    "material_density_kg_m3": 1200.0,
                    "material_price_per_kg": 4.0,
                },
                {
                    "id": "item-override",
                    "name": "Bracket",
                    "quantity": 1,
                    "unit_cost": 25.0,
                    "cad_volume_mm3_override": 1_000_000.0,
                    "material_density_kg_m3": 2700.0,
                    "material_price_per_kg": 3.0,
                },
                {
                    "id": "item-missing",
                    "name": "Gasket",
                    "quantity": 1,
                    "unit_cost": 5.0,
                    "component_id": c_no_cad,
                    "material_density_kg_m3": 1100.0,
                    "material_price_per_kg": 5.0,
                },
            ]
        },
    )
    assert put_resp.status_code == 200
    ev = put_resp.json()["evaluation"]
    assert ev["capex_breakdown"][0]["volume_source"] == "cad_manifest"
    assert ev["capex_breakdown"][0]["volume_mm3"] == 2_000_000.0
    assert math.isclose(ev["capex_breakdown"][0]["mass_kg_per_unit"], 2.4)
    assert math.isclose(ev["capex_breakdown"][0]["raw_material_floor_unit"], 9.6)
    assert math.isclose(ev["capex_breakdown"][0]["raw_material_floor_total"], 19.2)
    assert ev["capex_breakdown"][1]["volume_source"] == "manual_override"
    assert math.isclose(ev["capex_breakdown"][1]["raw_material_floor_total"], 8.1)
    assert ev["capex_breakdown"][2]["volume_source"] == "missing"
    assert ev["capex_breakdown"][2]["raw_material_floor_unit"] is None
    assert any(m["kind"] == "missing_cad_volume" and m["item_id"] == "item-missing" for m in ev["missing_items"])
    assert math.isclose(ev["total_raw_material_floor"], 27.3)

    # Fork into V1 and activate V1 -> project_id GET must resolve V1's remapped components & parent's shared bluecad manifest
    fork_v1 = isolated_client.post(
        f"/workspaces/{project_id}/design-versions",
        json={"label": "V1", "expected_active_version_id": v0_id, "mode": "fork", "profile_role": "target"},
    ).json()
    v1_id = next(v["id"] for v in fork_v1["versions"] if v["id"] != v0_id)
    v1_ws = next(v["data_workspace_id"] for v in fork_v1["versions"] if v["id"] == v1_id)
    isolated_client.post(
        f"/workspaces/{project_id}/design-versions/activate",
        json={"version_id": v1_id, "expected_active_version_id": v0_id},
    )
    v1_resp = isolated_client.get(f"/workspaces/{v1_ws}/economics").json()
    assert v1_resp["evaluation"]["capex_breakdown"][0]["volume_source"] == "cad_manifest"
    assert math.isclose(v1_resp["evaluation"]["total_raw_material_floor"], 27.3)


def test_production_drivers_cost_per_kg_tornado_sensitivity_and_missing() -> None:
    # Missing driver -> cost_per_kg_dry_weight is None + explicit missing_production_driver items
    partial = EconomicsModelInput(
        capex_items=[CapexItem(id="c1", name="PBR", unit_cost=10000.0)],
        production_drivers=ProductionDrivers(
            service_life_years=ProvenancedDriver(value=5.0, provenance="literature", source_note="Ref A"),
        ),
    )
    ev_partial = evaluate_economics(partial)
    assert ev_partial.cost_per_kg_dry_weight is None
    assert ev_partial.driver_sensitivities == []
    missing_names = {m.name for m in ev_partial.missing_items if m.kind == "missing_production_driver"}
    assert missing_names == {
        "maintenance_hours_per_month",
        "areal_productivity_g_m2_day",
        "specific_energy_kwh_per_kg",
        "maintenance_hourly_rate",
        "culture_area_m2",
        "electricity_price_per_kwh",
    }

    # Complete 4 drivers -> deterministic €/kg and tornado-ordered sensitivities
    # CAPEX = 10000, contingency = 0, periodic_maintenance = 0, service_life = 5 yr -> ann_capex = 2000
    # annual_dry_kg = (20 / 1000) * 100 * 300 = 600 kg
    # driver_maintenance_annual = 10 * 12 * 50 = 6000
    # driver_energy_annual = 600 * 2.0 * 0.25 = 300
    # effective_annual_cost = 2000 + 6000 + 300 = 8300
    # cost_per_kg_dry_weight = 8300 / 600 = 13.833333...
    full = EconomicsModelInput(
        assumptions=EconomicsAssumptions(default_lifetime_years=10.0, contingency_pct=0.0, periodic_maintenance_pct=0.0),
        capex_items=[CapexItem(id="c1", name="PBR", unit_cost=10000.0)],
        production_drivers=ProductionDrivers(
            service_life_years=ProvenancedDriver(value=5.0, provenance="literature", source_note="Ref 1", sensitivity_pct=20.0),
            maintenance_hours_per_month=ProvenancedDriver(value=10.0, provenance="measured", source_note="Log", sensitivity_pct=20.0),
            areal_productivity_g_m2_day=ProvenancedDriver(value=20.0, provenance="assumed", source_note="Pilot", sensitivity_pct=20.0),
            specific_energy_kwh_per_kg=ProvenancedDriver(value=2.0, provenance="literature", source_note="Ref 2", sensitivity_pct=20.0),
            maintenance_hourly_rate=50.0,
            culture_area_m2=100.0,
            operating_days_per_year=300.0,
            electricity_price_per_kwh=0.25,
        ),
    )
    ev_full = evaluate_economics(full)
    assert ev_full.default_lifetime_years == 5.0
    assert math.isclose(ev_full.annual_dry_kg, 600.0)
    assert math.isclose(ev_full.driver_maintenance_annual, 6000.0)
    assert math.isclose(ev_full.driver_energy_annual, 300.0)
    assert math.isclose(ev_full.effective_annual_cost, 8300.0)
    assert math.isclose(ev_full.cost_per_kg_dry_weight, 8300.0 / 600.0)
    assert [m for m in ev_full.missing_items if m.kind == "missing_production_driver"] == []
    assert len(ev_full.driver_sensitivities) == 4
    spreads = [row.delta_cost_per_kg_spread for row in ev_full.driver_sensitivities]
    assert spreads == sorted(spreads, reverse=True)
    assert ev_full.driver_sensitivities[0].driver == "areal_productivity_g_m2_day"
    by_driver = {row.driver: row for row in ev_full.driver_sensitivities}
    assert by_driver["service_life_years"].provenance == "literature"
    assert by_driver["maintenance_hours_per_month"].provenance == "measured"

    with pytest.raises(ValidationError):
        ProvenancedDriver(value=math.inf)


def test_v0_vs_v1_diff_hermes_tools_and_undo(isolated_client: TestClient) -> None:
    ws_resp = isolated_client.post("/workspaces", json={"name": "Diff Profiles", "slug": "diff-profiles"})
    assert ws_resp.status_code == 201
    project_id = ws_resp.json()["id"]

    v0_set = isolated_client.get(f"/workspaces/{project_id}/design-versions").json()
    v0_id = v0_set["active_version_id"]
    isolated_client.patch(
        f"/workspaces/{project_id}/design-versions/{v0_id}",
        json={"expected_active_version_id": v0_id, "profile_role": "prototype"},
    )

    # Save V0 prototype model (with 0 OPEX so base_total_annual_opex == 0 -> opex_delta_pct is None)
    isolated_client.put(
        f"/workspaces/{project_id}/economics",
        json={
            "assumptions": {"contingency_pct": 0.0, "periodic_maintenance_pct": 0.0},
            "capex_items": [{"id": "c1", "name": "Proto Unit", "unit_cost": 10000.0, "sourcing_kind": "3d_printed", "cad_volume_mm3_override": 1_000_000.0, "material_density_kg_m3": 1000.0, "material_price_per_kg": 10.0}],
            "production_drivers": {
                "service_life_years": {"value": 5.0, "provenance": "assumed"},
                "maintenance_hours_per_month": {"value": 10.0, "provenance": "assumed"},
                "areal_productivity_g_m2_day": {"value": 20.0, "provenance": "assumed"},
                "specific_energy_kwh_per_kg": {"value": 2.0, "provenance": "assumed"},
                "maintenance_hourly_rate": 50.0,
                "culture_area_m2": 100.0,
                "operating_days_per_year": 300.0,
                "electricity_price_per_kwh": 0.25,
            },
        },
    )

    # Fork V1 target and activate it
    fork = isolated_client.post(
        f"/workspaces/{project_id}/design-versions",
        json={"label": "V1 Target", "expected_active_version_id": v0_id, "mode": "fork", "profile_role": "target"},
    ).json()
    v1_id = next(v["id"] for v in fork["versions"] if v["id"] != v0_id)
    v1_ws = next(v["data_workspace_id"] for v in fork["versions"] if v["id"] == v1_id)
    isolated_client.post(
        f"/workspaces/{project_id}/design-versions/activate",
        json={"version_id": v1_id, "expected_active_version_id": v0_id},
    )

    # Update V1 via Hermes jarvis_economics_act (quotes + production_drivers)
    worker = SimpleNamespace(live_grants={})
    brief = SurfaceBrief(
        surface="none", route_id="none", workspace_id=project_id,
        summary="none", text="none", digest="sha256:" + "0" * 64,
    )
    _install_surface_grants(worker, project_id, "thread-484", SurfaceRef(route_id="none"), brief, question="check costs and CAPEX")
    act_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.economics_act")

    up_res = dispatch_tool(
        _make_call(
            capability_id="jarvis.economics_act",
            grant_id=act_grant.grant_id,
            workspace_id=project_id,
            thread_id="thread-484",
            arguments={
                "op": "upsert_capex_item",
                "item": {
                    "id": "c1",
                    "name": "Target Molded Unit",
                    "sourcing_kind": "custom_fabricated",
                    "quote_1k": {"unit_cost": 2500.0, "source": "Supplier A", "quote_date": "2026-12-10"},
                    "active_volume_tier": "1k",
                    "cad_volume_mm3_override": 1_000_000.0,
                    "material_density_kg_m3": 1000.0,
                    "material_price_per_kg": 5.0,
                },
            },
        ),
        live_grants=worker.live_grants,
    )
    assert up_res.status == "succeeded"
    assert up_res.result["written_by"] == "assistant"
    undo_token = up_res.result["undo_token"]
    assert undo_token

    drv_res = dispatch_tool(
        _make_call(
            capability_id="jarvis.economics_act",
            grant_id=act_grant.grant_id,
            workspace_id=project_id,
            thread_id="thread-484",
            arguments={
                "op": "set_production_drivers",
                "production_drivers": {
                    "service_life_years": {"value": 10.0, "provenance": "literature", "source_note": "Journal"},
                    "maintenance_hours_per_month": {"value": 4.0, "provenance": "measured", "source_note": "Plant"},
                    "areal_productivity_g_m2_day": {"value": 25.0, "provenance": "measured"},
                    "specific_energy_kwh_per_kg": {"value": 1.5, "provenance": "literature"},
                },
            },
        ),
        live_grants=worker.live_grants,
    )
    assert drv_res.status == "succeeded"
    assert drv_res.result["written_by"] == "assistant"
    drv_undo_token = drv_res.result["undo_token"]

    # HTTP diff endpoint
    diff_resp = isolated_client.get(
        f"/workspaces/{project_id}/design-versions/diff",
        params={"base_version_id": v0_id, "target_version_id": v1_id},
    )
    assert diff_resp.status_code == 200
    diff_json = diff_resp.json()
    assert diff_json["has_changes"] is True
    assert "economics changed" in diff_json["summary"]
    econ = diff_json["economics"]
    assert econ["base_profile_role"] == "prototype"
    assert econ["target_profile_role"] == "target"
    assert econ["base_total_capex_with_contingency"] == 10000.0
    assert econ["target_total_capex_with_contingency"] == 2500.0
    assert econ["capex_delta"] == -7500.0
    assert math.isclose(econ["capex_delta_pct"], -75.0)
    assert econ["opex_delta_pct"] is None
    assert econ["base_raw_material_floor"] == 10.0
    assert econ["target_raw_material_floor"] == 5.0
    assert econ["cost_per_kg_delta"] < 0

    # Hermes jarvis_economics_read(op="compare_versions") works from both project_id and v1_ws
    for ws in (project_id, v1_ws):
        ws_worker = SimpleNamespace(live_grants={})
        ws_brief = SurfaceBrief(
            surface="none", route_id="none", workspace_id=ws,
            summary="none", text="none", digest="sha256:" + "0" * 64,
        )
        _install_surface_grants(ws_worker, ws, "thread-484", SurfaceRef(route_id="none"), ws_brief, question="check costs and CAPEX")
        ws_read_grant = next(g for g in ws_worker.live_grants.values() if g.capability_id == "jarvis.economics_read")
        cmp_res = dispatch_tool(
            _make_call(
                capability_id="jarvis.economics_read",
                grant_id=ws_read_grant.grant_id,
                workspace_id=ws,
                thread_id="thread-484",
                arguments={"op": "compare_versions", "base_version_id": v0_id, "target_version_id": v1_id},
            ),
            live_grants=ws_worker.live_grants,
        )
        assert cmp_res.status == "succeeded"
        assert cmp_res.result["project_id"] == project_id
        assert cmp_res.result["economics"]["capex_delta"] == -7500.0

    # One-click undo restores V1 to prior state (before set_production_drivers)
    undo_resp = isolated_client.post(f"/workspaces/{v1_ws}/economics/undo/{drv_undo_token}")
    assert undo_resp.status_code == 200
    assert undo_resp.json()["model"]["production_drivers"]["service_life_years"]["value"] == 5.0

    # 7-tool budget check
    for surface in ("none", "process", "bluecad", "studio", "versions"):
        tools = _turn_tools(surface, "Compare V0 prototype vs V1 target should-cost CAPEX and €/kg")
        assert len(tools) <= 7
        assert "mcp__jarvis__jarvis_economics_read" in tools
        assert "mcp__jarvis__jarvis_economics_act" in tools
