"""Spec 472 — VERSION-PRIMARY-KPI-COMPARISON-1: deterministic primary-KPI comparison with Spec 484 cost."""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.core.paths import build_paths
from app.main import app
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.economics.models import (
    CapexItem,
    EconomicsAssumptions,
    EconomicsModelInput,
    ProductionDrivers,
    ProvenancedDriver,
)
from app.modules.economics.service import save_workspace_economics
from app.modules.workspaces import kpi_preferences


def _insert_result(
    workspace_id: str,
    name: str,
    value: str,
    unit: str,
    *,
    quantity: str = "productivity",
    status: str = "passed",
    digest: str = "sha256:testdigest",
    conditions: dict[str, Any] | None = None,
    created_at: str | None = None,
) -> tuple[str, str]:
    now = created_at or datetime.now(UTC).isoformat()
    run_id, batch_id = str(uuid4()), str(uuid4())
    with open_sqlite_connection() as conn:
        conn.execute(
            "INSERT INTO simulation_runs (id, workspace_id, run_label, status, created_at) VALUES (?, ?, 'Run', 'completed', ?)",
            (run_id, workspace_id, now),
        )
        conn.execute(
            "INSERT INTO simulation_result_batches (id, workspace_id, run_id, source_payload_digest, extractor_version, created_at) "
            "VALUES (?, ?, ?, ?, '1', ?)",
            (batch_id, workspace_id, run_id, digest, now),
        )
        conn.execute(
            "INSERT INTO simulation_result_values "
            "(id, batch_id, output_name, source_payload_digest, extractor_id, extractor_version, quantity, value_text, unit, conditions_json, status, created_at) "
            "VALUES (?, ?, ?, ?, 'ext', '1', ?, ?, ?, ?, ?, ?)",
            (
                str(uuid4()),
                batch_id,
                name,
                digest,
                quantity,
                value,
                unit,
                json.dumps(conditions or {"temp_C": 25}),
                status,
                now,
            ),
        )
        conn.commit()
    return run_id, batch_id


def _create_dynamic_run(
    workspace_id: str,
    job_id: str,
    *,
    scenario_id: str = "baseline",
    created_at: str = "2026-12-01T10:00:00Z",
    volumetric: float = 1.8,
    areal: float = 24.0,
    harvest_kg: float = 120.0,
    campaign_net: float = 1.5,
) -> str:
    job_dir: Path = build_paths().data_root / "process_dynamic" / workspace_id / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "productivity": {
            "volumetric_kg_m3_day": volumetric,
            "areal_kg_m2_day": areal,
            "harvest_kg": harvest_kg,
        },
        "campaign": {
            "loops": {
                "loop_1": {
                    "summary": {
                        "mean_last_k_net_volumetric_productivity_kg_m3_day": campaign_net,
                    }
                }
            }
        },
    }
    manifest_bytes = json.dumps(manifest).encode("utf-8")
    (job_dir / "manifest.json").write_bytes(manifest_bytes)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    record = {
        "job_id": job_id,
        "workspace_id": workspace_id,
        "scenario_id": scenario_id,
        "status": "succeeded",
        "created_at": created_at,
        "artifacts": {"manifest_sha256": manifest_sha},
    }
    (job_dir / "job.json").write_text(json.dumps(record), encoding="utf-8")
    return manifest_sha


def _save_cost(
    workspace_id: str,
    *,
    currency: str = "EUR",
    capex_cost: float = 1000.0,
    has_drivers: bool = True,
) -> None:
    drivers = (
        ProductionDrivers(
            service_life_years=ProvenancedDriver(value=10.0),
            areal_productivity_g_m2_day=ProvenancedDriver(value=10.0),
            culture_area_m2=100.0,
            operating_days_per_year=300.0,
            maintenance_hours_per_month=ProvenancedDriver(value=0.0),
            maintenance_hourly_rate=0.0,
            specific_energy_kwh_per_kg=ProvenancedDriver(value=0.0),
            electricity_price_per_kwh=0.0,
        )
        if has_drivers
        else ProductionDrivers()
    )
    save_workspace_economics(
        workspace_id,
        EconomicsModelInput(
            assumptions=EconomicsAssumptions(currency=currency),
            production_drivers=drivers,
            capex_items=[CapexItem(id="c1", name="Reactor", unit_cost=capex_cost, quantity=1, lifetime_years=10)]
            if capex_cost >= 0
            else [],
        ),
    )


def _setup_project(client: TestClient, labels: list[str]) -> tuple[str, list[dict[str, Any]]]:
    proj = client.post("/workspaces", json={"name": "Primary KPI Project", "slug": f"primary-kpi-{uuid4().hex[:8]}"}).json()
    pid = proj["id"]
    versions = client.get(f"/workspaces/{pid}/design-versions").json()["versions"]
    active = versions[0]["id"]
    for label in labels:
        resp = client.post(
            f"/workspaces/{pid}/design-versions",
            json={"label": label, "expected_active_version_id": active, "mode": "empty"},
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        versions = body["versions"]
        active = body["active_version_id"]
    return pid, versions


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path))
    initialize_database()
    with TestClient(app) as tc:
        yield tc


def test_ordering_ties_and_cost_independence(client: TestClient) -> None:
    pid, versions = _setup_project(client, ["Beta", "Alpha"])
    # versions[0] is default initial version ("Base" or "v1"), versions[1] is Beta, versions[2] is Alpha
    v0, v_beta, v_alpha = versions[0], versions[1], versions[2]

    _insert_result(v0["data_workspace_id"], "Productivity", "2.5", "kg/m3/day")
    _insert_result(v_beta["data_workspace_id"], "Productivity", "4.0", "kg/m3/day")
    _insert_result(v_alpha["data_workspace_id"], "Productivity", "4.0", "kg/m3/day")

    # Give Beta much higher cost than Alpha and v0; cost must NEVER change primary KPI ordering.
    _save_cost(v0["data_workspace_id"], capex_cost=100.0, has_drivers=True)
    _save_cost(v_beta["data_workspace_id"], capex_cost=50000.0, has_drivers=True)
    _save_cost(v_alpha["data_workspace_id"], capex_cost=200.0, has_drivers=True)

    kpi_id = "simulation_results::Productivity::productivity"
    res = client.post(
        f"/workspaces/{pid}/design-versions/primary-kpi",
        json={"primary_kpi": kpi_id, "sense": "maximize"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    # Tie between Alpha (4.0) and Beta (4.0) broken by label ("Alpha" < "Beta"), then v0 (2.5).
    assert [r["label"] for r in body["comparable"]] == ["Alpha", "Beta", v0["label"]]
    assert [r["rank"] for r in body["comparable"]] == [1, 2, 3]
    assert body["non_comparable"] == []

    # Minimize flips order: v0 (2.5) first, then Alpha (4.0), then Beta (4.0).
    res_min = client.post(
        f"/workspaces/{pid}/design-versions/primary-kpi",
        json={"primary_kpi": kpi_id, "sense": "minimize"},
    )
    assert res_min.status_code == 200
    assert [r["label"] for r in res_min.json()["comparable"]] == [v0["label"], "Alpha", "Beta"]


def test_no_silent_default_even_with_saved_preferences_and_cost_kpi_excluded(client: TestClient) -> None:
    pid, versions = _setup_project(client, ["V2"])
    v0, v2 = versions[0], versions[1]
    _insert_result(v0["data_workspace_id"], "Productivity", "3.0", "kg/m3/day")
    _insert_result(v2["data_workspace_id"], "Productivity", "5.0", "kg/m3/day")
    _save_cost(v0["data_workspace_id"], capex_cost=1000.0, has_drivers=True)

    # Save KPI preferences; primary KPI comparison must NEVER infer from them.
    kpi_preferences.save(
        pid,
        [{"kpi": "Productivity", "sense": "maximize", "weight": 5.0}],
        origin="user",
    )

    res = client.post(f"/workspaces/{pid}/design-versions/primary-kpi", json={})
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "selection_required"
    assert body["selected_kpi"] is None
    assert len(body["available_kpis"]) == 1
    assert body["available_kpis"][0]["output_name"] == "Productivity"

    # Cost KPIs are not eligible as primary KPI
    bad = client.post(
        f"/workspaces/{pid}/design-versions/primary-kpi",
        json={"primary_kpi": "cost_per_kg_dry_weight", "sense": "minimize"},
    )
    assert bad.status_code == 422
    assert bad.json()["detail"]["code"] == "cost_kpi_not_eligible"


def test_unit_mismatch_explicit_reference_unit_and_unspecified_group(client: TestClient) -> None:
    pid, versions = _setup_project(client, ["V2", "V3"])
    v0, v2, v3 = versions[0], versions[1], versions[2]
    _insert_result(v0["data_workspace_id"], "Yield", "10.0", "g/L")
    _insert_result(v2["data_workspace_id"], "Yield", "12.0", "g/L")
    _insert_result(v3["data_workspace_id"], "Yield", "0.015", "")  # unspecified unit

    kpi_id = "simulation_results::Yield::productivity"
    # Multiple units -> must require explicit reference_unit, never auto-pick majority!
    ask = client.post(
        f"/workspaces/{pid}/design-versions/primary-kpi",
        json={"primary_kpi": kpi_id, "sense": "maximize"},
    )
    assert ask.status_code == 200
    assert ask.json()["status"] == "unit_selection_required"
    assert set(ask.json()["available_units"]) == {"g/L", "unspecified"}

    # Selecting "g/L" puts V3 (unspecified) in non_comparable with unit_mismatch.
    chosen = client.post(
        f"/workspaces/{pid}/design-versions/primary-kpi",
        json={"primary_kpi": kpi_id, "sense": "maximize", "reference_unit": "g/L"},
    )
    assert chosen.status_code == 200
    body = chosen.json()
    assert body["status"] == "ok"
    assert [r["id"] for r in body["comparable"]] == [v2["id"], v0["id"]]
    assert len(body["non_comparable"]) == 1
    assert body["non_comparable"][0]["id"] == v3["id"]
    assert body["non_comparable"][0]["non_comparable_reason"] == "unit_mismatch"


def test_missing_exception_no_fallback_invalid_number_and_missing_provenance(client: TestClient) -> None:
    pid, versions = _setup_project(client, ["Exc", "BadNum", "Missing"])
    v_ok, v_exc, v_bad, v_miss = versions[0], versions[1], versions[2], versions[3]

    t1 = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    t2 = datetime.now(UTC).isoformat()

    # v_ok has missing source digest -> provenance labeled "provenienza non disponibile"
    _insert_result(v_ok["data_workspace_id"], "Biomass", "3.2", "g/L", digest="", created_at=t2)

    # v_exc has an older passed row and a newer exception row -> must NOT fall back to older passed row!
    _insert_result(v_exc["data_workspace_id"], "Biomass", "99.0", "g/L", status="passed", created_at=t1)
    _insert_result(v_exc["data_workspace_id"], "Biomass", "5.0", "g/L", status="exception", created_at=t2)

    # v_bad has invalid non-numeric value_text -> preserved in non_comparable
    _insert_result(v_bad["data_workspace_id"], "Biomass", "not-a-number", "g/L", status="passed", created_at=t2)

    kpi_id = "simulation_results::Biomass::productivity"
    res = client.post(
        f"/workspaces/{pid}/design-versions/primary-kpi",
        json={"primary_kpi": kpi_id, "sense": "maximize"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["single_comparable"] is True
    assert len(body["comparable"]) == 1
    assert body["comparable"][0]["id"] == v_ok["id"]
    assert body["comparable"][0]["primary"]["provenance"]["source_reference_label"] == "provenienza non disponibile"
    assert "nessun confronto relativo" in body["message"]

    non_comp = {r["id"]: r for r in body["non_comparable"]}
    assert non_comp[v_exc["id"]]["non_comparable_reason"] == "exception"
    assert non_comp[v_bad["id"]]["non_comparable_reason"] == "invalid_number"
    assert non_comp[v_bad["id"]]["primary"]["value_text"] == "not-a-number"
    assert non_comp[v_miss["id"]]["non_comparable_reason"] == "missing"


def test_zero_cost_missing_drivers_and_multi_currency(client: TestClient) -> None:
    pid, versions = _setup_project(client, ["ZeroEur", "UsdMissingDriver"])
    v_eur, v_zero, v_usd = versions[0], versions[1], versions[2]
    _insert_result(v_eur["data_workspace_id"], "Prod", "1.0", "kg/day")
    _insert_result(v_zero["data_workspace_id"], "Prod", "2.0", "kg/day")
    _insert_result(v_usd["data_workspace_id"], "Prod", "3.0", "kg/day")

    _save_cost(v_eur["data_workspace_id"], currency="EUR", capex_cost=1000.0, has_drivers=True)
    _save_cost(v_zero["data_workspace_id"], currency="EUR", capex_cost=0.0, has_drivers=True)
    _save_cost(v_usd["data_workspace_id"], currency="USD", capex_cost=500.0, has_drivers=False)

    res = client.post(
        f"/workspaces/{pid}/design-versions/primary-kpi",
        json={"primary_kpi": "simulation_results::Prod::productivity", "sense": "maximize"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["multiple_currencies"] is True
    assert body["currencies"] == ["EUR", "USD"]

    rows = {r["id"]: r for r in body["comparable"]}
    assert rows[v_zero["id"]]["cost"]["cost_per_kg_dry_weight"] == 0.0
    assert rows[v_zero["id"]]["cost"]["unit"] == "EUR/kg"
    assert rows[v_usd["id"]]["cost"]["cost_per_kg_dry_weight"] is None
    assert rows[v_usd["id"]]["cost"]["currency"] == "USD"
    assert rows[v_usd["id"]]["cost"]["missing_drivers"]


def test_dynamic_manifest_source_distinct_quantities_pareto_compat_and_hermes_parity(client: TestClient) -> None:
    pid, versions = _setup_project(client, ["DynB"])
    v_a, v_b = versions[0], versions[1]

    sha_a = _create_dynamic_run(v_a["data_workspace_id"], "job-a", scenario_id="summer", volumetric=2.1)
    sha_b = _create_dynamic_run(v_b["data_workspace_id"], "job-b", scenario_id="winter", volumetric=3.4)
    # Same output_name in simulation_results with different quantity must stay distinct!
    _insert_result(v_a["data_workspace_id"], "volumetric_productivity", "9.9", "kg/m3/day", quantity="sim_est")

    dyn_kpi_id = "process_dynamic::volumetric_productivity::volumetric_productivity"
    http_res = client.post(
        f"/workspaces/{pid}/design-versions/primary-kpi",
        json={"primary_kpi": dyn_kpi_id, "sense": "maximize"},
    )
    assert http_res.status_code == 200
    http_body = http_res.json()
    assert len(http_body["available_kpis"]) == 5  # 4 dynamic metrics + 1 simulation_results
    assert [r["id"] for r in http_body["comparable"]] == [v_b["id"], v_a["id"]]
    assert http_body["comparable"][0]["primary"]["provenance"]["manifest_digest"] == sha_b
    assert http_body["comparable"][0]["primary"]["conditions"] == {"scenario_id": "winter"}
    assert http_body["comparable"][1]["primary"]["provenance"]["manifest_digest"] == sha_a

    # Existing Pareto route remains unchanged
    pareto_get = client.get(f"/workspaces/{pid}/design-versions/pareto")
    assert pareto_get.status_code == 200

    # Hermes jarvis_knowledge_read parity
    now = datetime.now(UTC)
    session = AgentSessionRef(
        jarvis_thread_id="t1",
        hermes_session_id="s1",
        profile_id="isaac",
        workspace_id=pid,
        generation=1,
        upstream_revision="test",
    )
    call = StructuredToolCall(
        call_id="c1",
        capability_id="jarvis.knowledge_read",
        grant_id="g1",
        correlation_id="corr1",
        session_ref=session,
        arguments={
            "view": "version_primary_comparison",
            "workspace_id": pid,
            "primary_kpi": dyn_kpi_id,
            "sense": "maximize",
        },
        requested_at=now,
        deadline_at=now + timedelta(seconds=60),
    )
    result, err = dispatch_knowledge_read_tool(call, pid, "tool_error")
    assert result is not None, err
    assert result["view"] == "version_primary_comparison"
    assert [r["id"] for r in result["comparable"]] == [v_b["id"], v_a["id"]]
