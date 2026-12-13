"""Offline acceptance tests for Spec 479 — BLOCKER-COVERAGE-MAP-1."""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.core.bootstrap import initialize_storage
from app.core.database import initialize_database, open_sqlite_connection
from app.core.paths import build_paths
from app.core.schema import CURRENT_SCHEMA_MIGRATION_ID
from app.main import create_app
from app.modules.agents.hermes import broker_mcp
from app.modules.agents.hermes.knowledge_read_tool import (
    _VIEW_GROUPS,
    dispatch_knowledge_read_tool,
    scope_knowledge_views,
)
from app.modules.agents.hermes.supervisor import (
    _TOOL_CAPABILITIES,
    HERMES_TOOL_ALLOWLIST,
    PRODUCTION_CAPABILITY_REGISTRY,
    dispatch_tool,
)
from app.modules.ai.agent_contracts import (
    AgentSessionRef,
    CapabilityGrantRef,
    CapabilityScope,
    StructuredToolCall,
)
from app.modules.ai.thread_service import _turn_tools
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.modeling.models import RequirementCreate
from app.modules.modeling.service import create_requirement
from app.modules.process_stack import draft
from app.modules.process_stack.draft_models import ScanQuantity, SetScanSettings, SetUnitModel
from app.modules.workspaces import kpi_preferences
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace
from tests import cfd_run_fixtures
from tests.plumbing_170_support import pbr_ops, pin_of
from tests.test_216_reduced_model import laminar
from tests.test_quick_bounds_473 import SETTINGS, _make_card


def _knowledge_call(workspace_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(UTC)
    session = AgentSessionRef(
        jarvis_thread_id="thread-479",
        hermes_session_id="session-479",
        profile_id="isaac",
        workspace_id=workspace_id,
        generation=1,
        upstream_revision="test",
    )
    grant = CapabilityGrantRef(
        grant_id="grant-kread-479",
        capability_id="jarvis.knowledge_read",
        scope=CapabilityScope(workspace_id=workspace_id),
        issued_at=now,
        expires_at=now + timedelta(minutes=5),
        issuer="jarvis_policy",
    )
    call = StructuredToolCall(
        call_id=str(uuid4()),
        capability_id="jarvis.knowledge_read",
        grant_id=grant.grant_id,
        arguments=arguments,
        requested_at=now,
        deadline_at=now + timedelta(minutes=1),
        correlation_id="corr-479",
        session_ref=session,
    )
    result, err = dispatch_knowledge_read_tool(call, workspace_id, "failed", grant=grant)
    assert result is not None, f"knowledge_read refused: {err}"
    return result


def _act_call(workspace_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(UTC)
    session = AgentSessionRef(
        jarvis_thread_id="thread-479",
        hermes_session_id="session-479",
        profile_id="isaac",
        workspace_id=workspace_id,
        generation=1,
        upstream_revision="test",
    )
    grant = CapabilityGrantRef(
        grant_id="grant-bcact-479",
        capability_id="jarvis.blocker_coverage_act",
        scope=CapabilityScope(workspace_id=workspace_id, jarvis_thread_id="thread-479"),
        issued_at=now,
        expires_at=now + timedelta(minutes=5),
        issuer="jarvis_policy",
    )
    call = StructuredToolCall(
        call_id=str(uuid4()),
        capability_id="jarvis.blocker_coverage_act",
        grant_id=grant.grant_id,
        arguments=arguments,
        requested_at=now,
        deadline_at=now + timedelta(minutes=1),
        correlation_id="corr-479-act",
        session_ref=session,
    )
    res = dispatch_tool(call, live_grants={grant.grant_id: grant})
    assert res.status == "succeeded", f"blocker_coverage_act refused: {res.error_code}"
    assert res.result is not None
    return res.result


def _write_dynamic_run(
    workspace_id: str,
    draft_id: str,
    job_id: str,
    *,
    status: str = "succeeded",
    times: list[float] | None = None,
    series_channels: dict[str, list[float]] | None = None,
    card_limits_pin: dict[str, Any] | None = None,
    include_card_limits_pin: bool = True,
    scenario_id: str = "baseline",
) -> None:
    root = build_paths().data_root / "process_dynamic" / workspace_id / job_id
    root.mkdir(parents=True, exist_ok=True)
    input_payload = {
        "workspace_id": workspace_id,
        "draft_id": draft_id,
        "scenario_id": scenario_id,
        "start_epoch": 1_700_000_000.0,
        "scenario": {"thermal_mode": "prescribed", "carbon_mode": "off"},
        "units": [],
        "profiles": [],
    }
    (root / "input.json").write_text(json.dumps(input_payload), encoding="utf-8")
    t_arr = np.asarray(times if times is not None else [0.0, 3600.0, 7200.0], dtype=np.float64)
    ch_map = series_channels if series_channels is not None else {"PBR_O2": [0.21, 0.25, 0.28]}
    arrays: dict[str, np.ndarray] = {"t_s": t_arr}
    channels_meta: dict[str, str] = {"t_s": "s"}
    for name, vals in ch_map.items():
        arrays[name] = np.asarray(vals, dtype=np.float64)
        channels_meta[name] = "kg/m3"
    np.savez_compressed(root / "series.npz", **arrays)
    manifest: dict[str, Any] = {"fidelity": "T1", "channels": channels_meta, "units": [{"tag": "PBR"}]}
    if include_card_limits_pin:
        manifest["card_limits_pin"] = card_limits_pin if card_limits_pin is not None else {}
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    job_rec = {
        "job_id": job_id,
        "workspace_id": workspace_id,
        "draft_id": draft_id,
        "scenario_id": scenario_id,
        "status": status,
        "progress": 1.0 if status == "succeeded" else 0.0,
        "created_at": "2026-01-01T00:00:00Z",
        "artifacts": {
            "series_sha256": hashlib.sha256((root / "series.npz").read_bytes()).hexdigest(),
            "manifest_sha256": hashlib.sha256((root / "manifest.json").read_bytes()).hexdigest(),
            "rows": len(t_arr),
        },
        "identity": {"workspace_id": workspace_id, "draft_id": draft_id, "scenario_id": scenario_id},
    }
    (root / "job.json").write_text(json.dumps(job_rec), encoding="utf-8")


def _write_steady_run(
    workspace_id: str,
    draft_id: str,
    run_id: str,
    *,
    status: str = "completed",
    findings: list[dict[str, Any]] | None = None,
    balance_flagged: bool = False,
) -> None:
    d_dir = draft.draft_dir(workspace_id, draft_id)
    head = draft._head(d_dir)
    run_dir = d_dir / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "run_id": run_id,
        "draft_id": draft_id,
        "draft_revision": head["revision"],
        "status": status,
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:00:05Z",
        "action": "run",
        "streams": {},
        "units": {},
        "mass_balance": {"status": "calculated", "residual_kg_s": 0.0, "boundary_kg_s": {"feed": 1.0}},
        "outcome": {
            "state": "converged" if status == "completed" else "failed",
            "label": "Converged" if status == "completed" else "Failed",
            "failing": [],
            "results_available": "converged" if status == "completed" else "none",
        },
    }
    if findings:
        record["dwsim_check"] = {"findings": findings}
    if balance_flagged:
        record["mass_balance"] = {"status": "calculated", "residual_kg_s": 0.5, "boundary_kg_s": {"feed": 1.0}}
    (run_dir / "run.json").write_text(json.dumps(record), encoding="utf-8")


def test_ac1_migration_0045_and_crud_validation() -> None:
    info = initialize_database()
    assert info.schema_current.migration_id == CURRENT_SCHEMA_MIGRATION_ID
    assert info.schema_current.migration_id >= "0045_blocker_coverage_map"

    with open_sqlite_connection() as conn:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        assert {
            "design_blockers",
            "blocker_coverage_links",
            "blocker_measurements",
            "blocker_coverage_undo",
        } <= tables

    initialize_storage(seed_default=True)
    client = TestClient(create_app())
    ws = create_workspace(WorkspaceCreate(name="Blocker Proof", slug="blocker-proof"))
    req = create_requirement(ws.id, RequirementCreate(statement="Pressure drop limit", status="active"))

    # Create blockers on different test_articles (including custom label)
    r1 = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers",
        json={
            "title": "Circuit pressure drop",
            "test_article": "prototype",
            "priority": "fundamental",
            "linked_requirement_id": req.id,
            "kpi_category": "cost",
            "kpi_name": "Pumping power",
            "kpi_estimate_value": 120.0,
            "kpi_estimate_min": 90.0,
            "kpi_estimate_max": 160.0,
            "kpi_estimate_unit": "W",
            "kpi_estimate_source": "analytical estimate",
        },
    )
    assert r1.status_code == 201, r1.text
    b1_id = r1.json()["blocker"]["id"]

    r2 = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers",
        json={
            "title": "Seal endurance",
            "test_article": "bench-module-v2",
            "priority": "high",
            "kpi_category": "resistance_durability",
        },
    )
    assert r2.status_code == 201, r2.text
    b2_id = r2.json()["blocker"]["id"]

    # Filter by test_article
    filtered = client.get(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage",
        params={"test_article": "bench-module-v2"},
    )
    assert filtered.status_code == 200
    assert [b["id"] for b in filtered.json()["blockers"]] == [b2_id]
    assert "bench-module-v2" in filtered.json()["test_articles"]

    # Write-time validation (422) for mandatory evidence refs
    bad_links = [
        {"evidence_kind": "cfd_pipe_run", "component_id": "comp-1"},
        {"evidence_kind": "dynamic_run", "draft_id": "draft-1"},
        {"evidence_kind": "steady_run", "run_id": "run-1"},
        {"evidence_kind": "quick_bounds"},
        {"evidence_kind": "literature_note"},
    ]
    for bad in bad_links:
        resp = client.post(
            f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b1_id}/coverage-links",
            json=bad,
        )
        assert resp.status_code == 422, f"Expected 422 for {bad}, got {resp.status_code}"

    # Literature note alone cannot mark blocker covered
    lit = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b1_id}/coverage-links",
        json={"evidence_kind": "literature_note", "summary_note": "Standard textbook correlation"},
    )
    assert lit.status_code == 201
    assert lit.json()["blocker"]["coverage_level"] == "uncovered"

    # Measurements CRUD
    m_create = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b1_id}/measurements",
        json={
            "sensor_or_channel": "Differential pressure gauge",
            "measurement_point": "Inlet to outlet header",
            "duration_note": "4 h steady flow",
            "rationale": "Verify friction factor",
        },
    )
    assert m_create.status_code == 201
    m_id = m_create.json()["measurement"]["id"]

    m_patch = client.patch(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b1_id}/measurements/{m_id}",
        json={"duration_note": "8 h continuous"},
    )
    assert m_patch.status_code == 200
    assert m_patch.json()["measurement"]["duration_note"] == "8 h continuous"

    m_del = client.delete(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b1_id}/measurements/{m_id}"
    )
    assert m_del.status_code == 200
    assert m_del.json()["blocker"]["measurements"] == []

    # Retire blocker
    retire = client.patch(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b2_id}",
        json={"lifecycle_state": "retired"},
    )
    assert retire.status_code == 200
    all_after = client.get(f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage").json()
    assert [b["id"] for b in all_after["blockers"]] == [b1_id]


def test_ac3_live_evidence_resolution_and_missing_data_honesty(monkeypatch: pytest.MonkeyPatch) -> None:
    initialize_storage(seed_default=True)
    ws = create_workspace(WorkspaceCreate(name="Live Evidence", slug="live-evidence"))
    client = TestClient(create_app())

    # 1. CFD pipe runs: usable_with_warnings -> partial; not_usable -> missing_data; missing -> missing_data; usable -> covered
    comp_id = "comp-pipe-1"
    cfd_warn = cfd_run_fixtures.write_run(ws.id, comp_id, laminar(re=200.0))
    for rid in (cfd_warn,):
        rpath = cfd_run_fixtures.run_dir(ws.id, comp_id, rid) / "run.json"
        rec = json.loads(rpath.read_text(encoding="utf-8"))
        rec["mesh_status"] = "accepted"
        rpath.write_text(json.dumps(rec), encoding="utf-8")
    cfd_bad = cfd_run_fixtures.write_run(ws.id, comp_id, laminar(re=200.0), converged=False, status="unmeasured")
    cfd_usable = cfd_run_fixtures.write_run(ws.id, comp_id, laminar(re=200.0))
    rpath_u = cfd_run_fixtures.run_dir(ws.id, comp_id, cfd_usable) / "run.json"
    rec_u = json.loads(rpath_u.read_text(encoding="utf-8"))
    rec_u["mesh_status"] = "accepted"
    rpath_u.write_text(json.dumps(rec_u), encoding="utf-8")

    # 2. Quick bounds: missing inputs vs computed
    d_missing = draft.create_draft(ws.id, "qb-missing")
    draft.patch(ws.id, d_missing["draft_id"], d_missing["revision"], pbr_ops())

    d_ok = draft.create_draft(ws.id, "qb-ok")
    card = _make_card(ws.id)
    ops_ok = [
        *pbr_ops(),
        SetUnitModel(op="set_unit_model", unit="pbr", model=pin_of(card)),  # type: ignore[arg-type]
        SetScanSettings(
            op="set_scan_settings",
            unit=None,
            values={k: ScanQuantity(value=v[0], unit=v[1]) for k, v in SETTINGS.items()},
        ),
    ]
    draft.patch(ws.id, d_ok["draft_id"], d_ok["revision"], ops_ok)

    # 3. Dynamic runs: unpinned -> missing_data, exceeded limit -> partial, clean pinned -> usable
    dyn_unpinned = uuid4().hex
    _write_dynamic_run(ws.id, d_ok["draft_id"], dyn_unpinned, include_card_limits_pin=False)
    dyn_exceeded = uuid4().hex
    _write_dynamic_run(
        ws.id,
        d_ok["draft_id"],
        dyn_exceeded,
        card_limits_pin={"PBR": {"unit_id": "pbr", "quantity_limits": {}}},
    )
    dyn_clean = uuid4().hex
    _write_dynamic_run(
        ws.id,
        d_ok["draft_id"],
        dyn_clean,
        card_limits_pin={},
    )

    # 4. Steady runs: failed -> missing_data, converged -> usable
    steady_fail = uuid4().hex
    _write_steady_run(ws.id, d_ok["draft_id"], steady_fail, status="failed")
    steady_ok = uuid4().hex
    _write_steady_run(ws.id, d_ok["draft_id"], steady_ok, status="completed")

    def make_blocker(title: str, doubt: str = "none") -> str:
        r = client.post(
            f"/project-knowledge/workspaces/{ws.id}/design-map/blockers",
            json={"title": title, "priority": "fundamental", "residual_doubt_kind": doubt},
        )
        assert r.status_code == 201
        return str(r.json()["blocker"]["id"])

    # Missing CFD run -> missing_data
    b_cfd_missing = make_blocker("CFD missing")
    r = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_cfd_missing}/coverage-links",
        json={"evidence_kind": "cfd_pipe_run", "component_id": comp_id, "run_id": "0" * 32},
    )
    assert r.json()["blocker"]["coverage_level"] == "missing_data"
    assert r.json()["coverage_link"]["resolved"]["reliability"] == "missing_data"

    # Not usable CFD run -> missing_data
    b_cfd_bad = make_blocker("CFD not usable")
    r = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_cfd_bad}/coverage-links",
        json={"evidence_kind": "cfd_pipe_run", "component_id": comp_id, "run_id": cfd_bad},
    )
    assert r.json()["coverage_link"]["resolved"]["reliability"] == "not_usable"
    assert r.json()["blocker"]["coverage_level"] == "missing_data"

    # Usable_with_warnings CFD run -> partial, includes unmodeled & case_manifest_digest
    b_cfd_warn = make_blocker("CFD warn")
    r = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_cfd_warn}/coverage-links",
        json={"evidence_kind": "cfd_pipe_run", "component_id": comp_id, "run_id": cfd_warn, "validation_case_ref": "val-1"},
    )
    assert r.json()["coverage_link"]["resolved"]["reliability"] == "partial"
    assert r.json()["coverage_link"]["resolved"]["coverage_status"] == "known"
    assert len(r.json()["coverage_link"]["resolved"]["unmodeled"]) > 0
    assert r.json()["coverage_link"]["resolved"]["case_manifest_digest"] == cfd_run_fixtures.DIGEST
    assert r.json()["blocker"]["coverage_level"] == "partial"

    # Quick bounds missing vs computed
    b_qb_miss = make_blocker("QB missing")
    r = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_qb_miss}/coverage-links",
        json={"evidence_kind": "quick_bounds", "draft_id": d_missing["draft_id"]},
    )
    assert r.json()["coverage_link"]["resolved"]["reliability"] == "missing_data"
    assert r.json()["blocker"]["coverage_level"] == "missing_data"

    b_qb_ok = make_blocker("QB computed")
    r = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_qb_ok}/coverage-links",
        json={"evidence_kind": "quick_bounds", "draft_id": d_ok["draft_id"]},
    )
    assert r.json()["coverage_link"]["resolved"]["reliability"] == "partial"
    assert r.json()["coverage_link"]["resolved"]["binding_constraint"] is not None
    assert r.json()["blocker"]["coverage_level"] == "partial"

    # Dynamic unpinned -> missing_data; exceeded/missing limits -> partial; clean -> covered (with validation_case_ref)
    b_dyn_unpinned = make_blocker("Dyn unpinned")
    r = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_dyn_unpinned}/coverage-links",
        json={"evidence_kind": "dynamic_run", "draft_id": d_ok["draft_id"], "run_id": dyn_unpinned},
    )
    assert r.json()["coverage_link"]["resolved"]["reliability"] == "missing_data"
    assert r.json()["blocker"]["coverage_level"] == "missing_data"

    b_dyn_exceeded = make_blocker("Dyn partial")
    r = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_dyn_exceeded}/coverage-links",
        json={"evidence_kind": "dynamic_run", "draft_id": d_ok["draft_id"], "run_id": dyn_exceeded},
    )
    assert r.json()["coverage_link"]["resolved"]["reliability"] == "partial"
    assert r.json()["blocker"]["coverage_level"] == "partial"

    b_dyn_clean = make_blocker("Dyn covered")
    r = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_dyn_clean}/coverage-links",
        json={
            "evidence_kind": "dynamic_run",
            "draft_id": d_ok["draft_id"],
            "run_id": dyn_clean,
            "validation_case_ref": "dyn-bench-01",
        },
    )
    assert r.json()["coverage_link"]["resolved"]["reliability"] == "usable"
    assert r.json()["blocker"]["coverage_level"] == "covered"

    # Steady failed -> missing_data; converged -> covered (with validation_case_ref)
    b_st_fail = make_blocker("Steady fail")
    r = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_st_fail}/coverage-links",
        json={"evidence_kind": "steady_run", "draft_id": d_ok["draft_id"], "run_id": steady_fail},
    )
    assert r.json()["blocker"]["coverage_level"] == "missing_data"

    b_st_ok = make_blocker("Steady ok")
    r = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_st_ok}/coverage-links",
        json={
            "evidence_kind": "steady_run",
            "draft_id": d_ok["draft_id"],
            "run_id": steady_ok,
            "validation_case_ref": "steady-bench-01",
        },
    )
    assert r.json()["blocker"]["coverage_level"] == "covered"

    # Residual doubt missing_data overrides usable run -> missing_data
    b_doubt = make_blocker("Doubt missing", doubt="missing_data")
    r = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_doubt}/coverage-links",
        json={
            "evidence_kind": "steady_run",
            "draft_id": d_ok["draft_id"],
            "run_id": steady_ok,
            "validation_case_ref": "steady-bench-01",
        },
    )
    assert r.json()["blocker"]["coverage_level"] == "missing_data"

    # Live resolution never caches stale verdicts: when CFD quality becomes "usable", blocker becomes "covered"
    b_cfd_live = make_blocker("CFD live upgrade")
    client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_cfd_live}/coverage-links",
        json={"evidence_kind": "cfd_pipe_run", "component_id": comp_id, "run_id": cfd_usable, "validation_case_ref": "cfd-val-1"},
    )
    orig_read_run = case_runs.read_run
    monkeypatch.setattr(
        case_runs,
        "read_run",
        lambda w, c, rid: {
            **orig_read_run(w, c, rid),
            "quality": {
                **orig_read_run(w, c, rid)["quality"],
                "label": "usable",
                "reasons": [],
            },
        }
        if rid == cfd_usable
        else orig_read_run(w, c, rid),
    )
    upgraded = client.get(f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage").json()
    b_live_row = next(b for b in upgraded["blockers"] if b["id"] == b_cfd_live)
    assert b_live_row["coverage_level"] == "covered"


def test_ac4_deterministic_ranking_and_kpi_ordering() -> None:
    initialize_storage(seed_default=True)
    ws = create_workspace(WorkspaceCreate(name="Rank & KPI", slug="rank-kpi"))
    client = TestClient(create_app())

    kpi_preferences.save(
        ws.id,
        objectives=[
            {"kpi": "Specific yield", "sense": "maximize", "weight": 1.0},
            {"kpi": "Capex per unit", "sense": "minimize", "weight": 1.0},
        ],
        origin="user",
    )

    # Create blockers in reverse order to verify deterministic sort
    b_norm = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers",
        json={"title": "Normal open", "priority": "normal", "kpi_category": "cost", "kpi_name": "Unit cost"},
    ).json()["blocker"]
    b_settled = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers",
        json={
            "title": "Fundamental settled",
            "priority": "fundamental",
            "status": "settled_by_test",
            "kpi_category": "productivity",
            "kpi_name": "Specific yield",
            "kpi_estimate_value": 1.4,
            "kpi_estimate_unit": "kg/m3/d",
        },
    ).json()["blocker"]
    b_fund_miss = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers",
        json={
            "title": "Fundamental missing",
            "priority": "fundamental",
            "residual_doubt_kind": "missing_data",
            "kpi_category": "resistance_durability",
        },
    ).json()["blocker"]
    b_fund_uncov = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers",
        json={"title": "Fundamental uncovered", "priority": "fundamental", "kpi_category": "productivity"},
    ).json()["blocker"]

    data = client.get(f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage").json()
    assert [b["id"] for b in data["blockers"]] == [
        b_fund_uncov["id"],
        b_fund_miss["id"],
        b_settled["id"],
        b_norm["id"],
    ]
    assert data["blockers"][0]["recommended_next_action"] == "run_simulation"
    assert data["blockers"][1]["recommended_next_action"] == "supply_missing_data"
    assert data["blockers"][2]["recommended_next_action"] == "settled"

    kpis = data["kpis"]
    categories = [row["category"] for row in kpis]
    assert categories == ["productivity", "productivity", "resistance_durability", "cost", "other"]
    # Unlinked workspace KPI preference ("Capex per unit") appears under "other" with state="missing"
    pref_row = kpis[-1]
    assert pref_row["kpi_name"] == "Capex per unit"
    assert pref_row["state"] == "missing"
    assert pref_row["from_workspace_preferences"] is True
    # Missing estimate on productivity blocker is explicitly "missing", never 0 or ok
    assert kpis[0]["state"] == "missing"
    assert kpis[1]["state"] == "present"


def test_ac5_suggest_from_dynamic_reuses_discriminating_experiment() -> None:
    initialize_storage(seed_default=True)
    ws = create_workspace(WorkspaceCreate(name="Dyn Suggest", slug="dyn-suggest"))
    client = TestClient(create_app())

    d = draft.create_draft(ws.id, "dyn-draft")
    blocker = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers",
        json={"title": "Growth kinetics divergence", "priority": "fundamental"},
    ).json()["blocker"]
    bid = blocker["id"]

    # Existing user measurement must never be overwritten
    existing = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{bid}/measurements",
        json={"sensor_or_channel": "User baseline probe", "measurement_point": "Inlet"},
    ).json()["measurement"]

    j1 = uuid4().hex
    j2 = uuid4().hex
    _write_dynamic_run(
        ws.id,
        d["draft_id"],
        j1,
        times=[0.0, 3600.0, 7200.0],
        series_channels={"PBR_O2": [0.2, 0.2, 0.2], "PBR_pH": [7.0, 7.0, 7.0]},
        scenario_id="hyp-a",
    )
    _write_dynamic_run(
        ws.id,
        d["draft_id"],
        j2,
        times=[0.0, 3600.0, 7200.0],
        series_channels={"PBR_O2": [0.2, 1.5, 2.0], "PBR_pH": [7.0, 7.0, 7.0]},
        scenario_id="hyp-b",
    )

    resp = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{bid}/measurements/suggest-from-dynamic",
        json={"draft_id": d["draft_id"], "job_ids": [j1, j2], "default_rel": 0.05},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ok"
    assert body["proposals"][0]["sensor_or_channel"] == "PBR_O2"
    assert "clock " in body["proposals"][0]["measurement_point"]
    assert body["proposals"][0]["discriminating_score"] > 3.0

    # Refusal when < 2 runs
    refused = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{bid}/measurements/suggest-from-dynamic",
        json={"draft_id": d["draft_id"], "job_ids": [j1]},
    )
    assert refused.status_code == 200
    assert refused.json()["status"] == "refused"
    assert refused.json()["code"] == "TOO_FEW_RUNS"

    # Existing user measurement remained untouched
    after = client.get(f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage").json()
    assert [m["id"] for m in after["blockers"][0]["measurements"]] == [existing["id"]]

    # Even with persist=True, existing user measurement is preserved and never overwritten
    persisted = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{bid}/measurements/suggest-from-dynamic",
        json={"draft_id": d["draft_id"], "job_ids": [j1, j2], "default_rel": 0.05, "persist": True},
    )
    assert persisted.status_code == 200
    assert len(persisted.json()["created_measurements"]) >= 1
    after_persist = client.get(f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage").json()
    meas_ids = [m["id"] for m in after_persist["blockers"][0]["measurements"]]
    assert existing["id"] in meas_ids
    assert len(meas_ids) >= 2


def test_ac6_assistant_tools_undo_and_7_tool_cap() -> None:
    initialize_storage(seed_default=True)
    ws = create_workspace(WorkspaceCreate(name="Assistant Undo", slug="assistant-undo"))
    client = TestClient(create_app())

    # 1. Tool registration & 7-tool surface cap
    assert "blocker_coverage" in _VIEW_GROUPS["general"]
    assert "blocker_coverage" in scope_knowledge_views("none", "Which blocker is least covered?")
    assert "jarvis_blocker_coverage_act" in {t["name"] for t in broker_mcp._TOOLS}
    assert "mcp__jarvis__jarvis_blocker_coverage_act" in HERMES_TOOL_ALLOWLIST
    assert _TOOL_CAPABILITIES.get("jarvis_blocker_coverage_act") == "jarvis.blocker_coverage_act"
    assert any(
        d.capability_id == "jarvis.blocker_coverage_act"
        for d in PRODUCTION_CAPABILITY_REGISTRY.for_route("ai-threads")
    )
    for surface in ("none", "process", "bluecad", "studio", "versions"):
        default_tools = _turn_tools(surface, "What is the result?")
        assert len(default_tools) <= 7
        assert "mcp__jarvis__jarvis_blocker_coverage_act" not in default_tools
        blocker_tools = _turn_tools(surface, "Which blocker is least covered? Propose a measurement.")
        assert len(blocker_tools) <= 7
        assert "mcp__jarvis__jarvis_blocker_coverage_act" in blocker_tools

    # 2. Assistant creates blocker + link + measurement -> tagged written_by="assistant"
    b_res = _act_call(
        ws.id,
        {
            "op": "create_blocker",
            "title": "Assistant proposed blocker",
            "test_article": "pilot",
            "priority": "fundamental",
            "kpi_category": "productivity",
            "kpi_name": "Throughput",
        },
    )
    b_id = b_res["blocker"]["id"]
    b_undo = b_res["undo_token"]
    assert b_res["blocker"]["written_by"] == "assistant"
    assert b_undo is not None

    m_res = _act_call(
        ws.id,
        {
            "op": "propose_measurement",
            "blocker_id": b_id,
            "sensor_or_channel": "Flow meter",
            "measurement_point": "Main loop",
        },
    )
    assert m_res["measurement"]["written_by"] == "assistant"

    # Read view via jarvis_knowledge_read
    kread = _knowledge_call(ws.id, {"view": "blocker_coverage", "query": "pilot"})
    assert kread["view"] == "blocker_coverage"
    assert len(kread["blockers"]) == 1
    assert kread["blockers"][0]["id"] == b_id
    assert kread["blockers"][0]["written_by"] == "assistant"
    rest_map = client.get(f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage").json()
    assert rest_map["blockers"][0]["active_undo_token"] == b_undo

    # Add a user-authored child link -> parent-blocker undo MUST refuse with 409 Conflict
    user_link = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_id}/coverage-links",
        json={"evidence_kind": "literature_note", "summary_note": "User reference"},
    )
    assert user_link.status_code == 201
    user_link_id = user_link.json()["coverage_link"]["id"]

    conflict = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage/undo/{b_undo}"
    )
    assert conflict.status_code == 409
    assert user_link_id in conflict.json()["detail"]["message"]

    # Remove user-authored child -> parent-blocker undo now succeeds atomically retiring assistant children
    del_user = client.delete(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_id}/coverage-links/{user_link_id}"
    )
    assert del_user.status_code == 200

    undo_ok = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage/undo/{b_undo}"
    )
    assert undo_ok.status_code == 200, undo_ok.text
    assert undo_ok.json()["entity_id"] == b_id
    assert any(cid.startswith("measurement:") for cid in undo_ok.json()["retired_child_ids"])

    # Blocker and assistant measurement are retired (no longer live)
    after = client.get(f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage").json()
    assert after["blockers"] == []

    # Second undo of same token returns 409
    undo_again = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage/undo/{b_undo}"
    )
    assert undo_again.status_code == 409

    # Assistant update_blocker + undo restores prior fields
    b2 = _act_call(ws.id, {"op": "create_blocker", "title": "Initial title", "priority": "normal"})["blocker"]
    upd = _act_call(
        ws.id,
        {"op": "update_blocker", "blocker_id": b2["id"], "title": "Edited title", "priority": "fundamental"},
    )
    assert upd["blocker"]["title"] == "Edited title"
    upd_undo = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage/undo/{upd['undo_token']}"
    )
    assert upd_undo.status_code == 200
    after_upd_undo = client.get(f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage").json()
    restored = next(b for b in after_upd_undo["blockers"] if b["id"] == b2["id"])
    assert restored["title"] == "Initial title"
    assert restored["priority"] == "normal"

    # Assistant link_evidence + unlink_evidence + update_measurement + remove_measurement + retire_blocker
    l_res = _act_call(
        ws.id,
        {"op": "link_evidence", "blocker_id": b2["id"], "evidence_kind": "literature_note", "summary_note": "Ref"},
    )
    _act_call(ws.id, {"op": "unlink_evidence", "blocker_id": b2["id"], "link_id": l_res["coverage_link"]["id"]})
    pm = _act_call(
        ws.id,
        {"op": "propose_measurement", "blocker_id": b2["id"], "sensor_or_channel": "Temp probe"},
    )["measurement"]
    um = _act_call(
        ws.id,
        {"op": "update_measurement", "blocker_id": b2["id"], "measurement_id": pm["id"], "duration_note": "2 h"},
    )
    assert um["measurement"]["duration_note"] == "2 h"
    _act_call(ws.id, {"op": "remove_measurement", "blocker_id": b2["id"], "measurement_id": pm["id"]})
    _act_call(ws.id, {"op": "retire_blocker", "blocker_id": b2["id"]})
    final_map = client.get(f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage").json()
    assert final_map["blockers"] == []


def test_p1_cfd_component_id_path_traversal_blocked() -> None:
    initialize_storage(seed_default=True)
    ws_a = create_workspace(WorkspaceCreate(name="WS Alpha", slug="ws-alpha"))
    ws_b = create_workspace(WorkspaceCreate(name="WS Beta", slug="ws-beta"))
    client = TestClient(create_app())

    secret_run_id = cfd_run_fixtures.write_run(ws_b.id, "comp-secret", laminar(re=200.0))
    blocker = client.post(
        f"/project-knowledge/workspaces/{ws_a.id}/design-map/blockers",
        json={"title": "Traversal probe", "priority": "fundamental"},
    ).json()["blocker"]
    b_id = blocker["id"]

    traversal_comp = f"../../{ws_b.id}/design_cfd_runs/comp-secret"
    for bad_comp in (traversal_comp, "..", ".", "comp/sub", "comp\\sub", "bad\x00id"):
        resp = client.post(
            f"/project-knowledge/workspaces/{ws_a.id}/design-map/blockers/{b_id}/coverage-links",
            json={
                "evidence_kind": "cfd_pipe_run",
                "component_id": bad_comp,
                "run_id": secret_run_id,
            },
        )
        assert resp.status_code == 422, f"Expected 422 for component_id={bad_comp!r}, got {resp.status_code}"

    # Pre-existing DB row with traversal component_id must resolve to missing_data and never leak ws_b's run
    link_id = str(uuid4())
    now = datetime.now(UTC).isoformat()
    with open_sqlite_connection() as conn:
        conn.execute(
            """
            INSERT INTO blocker_coverage_links (
                id, workspace_id, blocker_id, evidence_kind, component_id, draft_id, run_id,
                validation_case_ref, summary_note, written_by, lifecycle_state, created_at, updated_at
            ) VALUES (?, ?, ?, 'cfd_pipe_run', ?, NULL, ?, NULL, NULL, 'user', 'live', ?, ?)
            """,
            (link_id, ws_a.id, b_id, traversal_comp, secret_run_id, now, now),
        )
        conn.commit()

    cov = client.get(f"/project-knowledge/workspaces/{ws_a.id}/design-map/blocker-coverage").json()
    link = cov["blockers"][0]["coverage_links"][0]
    assert link["id"] == link_id
    assert link["resolved"]["reliability"] == "missing_data"
    assert link["resolved"]["owner_state"] == "missing"
    assert link["resolved"]["case_manifest_digest"] is None


def test_legacy_0044_to_0045_upgrade_preserves_existing_rows() -> None:
    initialize_database()
    with open_sqlite_connection() as conn:
        conn.execute(
            "INSERT INTO workspaces (id, name, slug, status, created_at, updated_at) "
            "VALUES ('w-0044', 'Legacy 44', 'legacy-44', 'active', 't0', 't0')"
        )
        conn.execute(
            "INSERT INTO requirements (id, workspace_id, statement, status, created_at, updated_at) "
            "VALUES ('r-0044', 'w-0044', 'Keep thermal margin', 'active', 't0', 't0')"
        )
        conn.execute(
            "INSERT INTO design_variables (id, workspace_id, name, unit, state, lifecycle_state, created_at, updated_at) "
            "VALUES ('dv-0044', 'w-0044', 'Loop flow rate', 'm3/h', 'bounded', 'live', 't0', 't0')"
        )
        for stmt in (
            "DROP TABLE blocker_coverage_undo",
            "DROP TABLE blocker_measurements",
            "DROP TABLE blocker_coverage_links",
            "DROP TABLE design_blockers",
            "DELETE FROM schema_migrations WHERE migration_id = '0045_blocker_coverage_map'",
        ):
            conn.execute(stmt)
        conn.commit()

    info = initialize_database()
    assert info.schema_current.migration_id >= "0045_blocker_coverage_map"
    with open_sqlite_connection() as conn:
        applied = {
            r[0]
            for r in conn.execute("SELECT migration_id FROM schema_migrations WHERE status = 'applied'").fetchall()
        }
        assert "0045_blocker_coverage_map" in applied
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        assert {
            "design_blockers",
            "blocker_coverage_links",
            "blocker_measurements",
            "blocker_coverage_undo",
        } <= tables
        req = conn.execute("SELECT statement FROM requirements WHERE id = 'r-0044'").fetchone()
        dv = conn.execute("SELECT name, unit, state FROM design_variables WHERE id = 'dv-0044'").fetchone()
        assert tuple(req) == ("Keep thermal margin",)
        assert tuple(dv) == ("Loop flow rate", "m3/h", "bounded")


def test_undo_create_refuses_user_edited_entity_and_invalidates_update_tokens() -> None:
    initialize_storage(seed_default=True)
    ws = create_workspace(WorkspaceCreate(name="Undo Guards", slug="undo-guards"))
    client = TestClient(create_app())

    # 1. Blocker edited by user after assistant creation -> undo create returns 409
    b_res = _act_call(ws.id, {"op": "create_blocker", "title": "Assistant blocker"})
    b_id = b_res["blocker"]["id"]
    b_undo = b_res["undo_token"]
    assert client.patch(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_id}",
        json={"title": "User refined blocker"},
    ).status_code == 200
    b_conflict = client.post(f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage/undo/{b_undo}")
    assert b_conflict.status_code == 409

    # 2. Measurement edited by user after assistant creation -> undo create returns 409
    m_res = _act_call(ws.id, {"op": "propose_measurement", "blocker_id": b_id, "sensor_or_channel": "O2 probe"})
    m_id = m_res["measurement"]["id"]
    m_undo = m_res["undo_token"]
    assert client.patch(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_id}/measurements/{m_id}",
        json={"duration_note": "User 4 h"},
    ).status_code == 200
    m_conflict = client.post(f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage/undo/{m_undo}")
    assert m_conflict.status_code == 409

    # 3. Undoing assistant measurement create invalidates subsequent update undo tokens so they cannot replay
    m2_create = _act_call(ws.id, {"op": "propose_measurement", "blocker_id": b_id, "sensor_or_channel": "pH probe"})
    m2_id = m2_create["measurement"]["id"]
    m2_create_undo = m2_create["undo_token"]
    m2_upd = _act_call(
        ws.id,
        {"op": "update_measurement", "blocker_id": b_id, "measurement_id": m2_id, "duration_note": "6 h"},
    )
    m2_upd_undo = m2_upd["undo_token"]

    assert client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage/undo/{m2_create_undo}"
    ).status_code == 200
    replay = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage/undo/{m2_upd_undo}"
    )
    assert replay.status_code == 409
    live_meas_ids = {
        m["id"]
        for m in client.get(f"/project-knowledge/workspaces/{ws.id}/design-map/blocker-coverage").json()["blockers"][0]["measurements"]
    }
    assert m2_id not in live_meas_ids


def test_retired_blocker_and_measurement_update_guards() -> None:
    initialize_storage(seed_default=True)
    ws = create_workspace(WorkspaceCreate(name="Retired Guards", slug="retired-guards"))
    client = TestClient(create_app())

    b_id = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers",
        json={"title": "Blocker A"},
    ).json()["blocker"]["id"]
    m_id = client.post(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_id}/measurements",
        json={"sensor_or_channel": "Flow sensor"},
    ).json()["measurement"]["id"]

    assert client.delete(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_id}/measurements/{m_id}"
    ).status_code == 200
    assert client.patch(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_id}/measurements/{m_id}",
        json={"duration_note": "edit while retired"},
    ).status_code == 409
    assert client.patch(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_id}/measurements/{m_id}",
        json={"lifecycle_state": "retired"},
    ).status_code == 409
    m_restore = client.patch(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_id}/measurements/{m_id}",
        json={"lifecycle_state": "live", "duration_note": "restored"},
    )
    assert m_restore.status_code == 200
    assert m_restore.json()["measurement"]["lifecycle_state"] == "live"
    assert m_restore.json()["measurement"]["duration_note"] == "restored"

    assert client.patch(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_id}",
        json={"lifecycle_state": "retired"},
    ).status_code == 200
    assert client.patch(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_id}",
        json={"title": "edit while retired"},
    ).status_code == 409
    b_restore = client.patch(
        f"/project-knowledge/workspaces/{ws.id}/design-map/blockers/{b_id}",
        json={"lifecycle_state": "live", "title": "Blocker A restored"},
    )
    assert b_restore.status_code == 200
    assert b_restore.json()["blocker"]["lifecycle_state"] == "live"
    assert b_restore.json()["blocker"]["title"] == "Blocker A restored"
