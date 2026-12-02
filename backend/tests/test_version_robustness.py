"""Spec 411 — VERSION-SCENARIO-ROBUSTNESS-1: scenario-envelope robustness across Design versions."""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.database import get_database_path, initialize_database
from app.core.paths import build_paths
from app.main import app
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.workspaces.version_robustness import evaluate_robustness


def _v(vid: str, label: str, scenarios: dict[str, float]) -> dict[str, Any]:
    return {"id": vid, "label": label, "scenarios": scenarios}


# ---- 1. Pure math: percentiles, senses, fragile-winner detection, incomplete, refusals ----


def test_percentiles_and_fragile_winner_detected() -> None:
    # A wins on sunny (10.0) but crashes on cloudy (1.0); B is steady (5.0..7.0).
    versions = [
        _v("vA", "Aggressive", {"s1_cloudy": 1.0, "s2_mild": 4.0, "s3_warm": 7.0, "s4_sunny": 10.0}),
        _v("vB", "Balanced", {"s1_cloudy": 5.0, "s2_mild": 5.5, "s3_warm": 6.5, "s4_sunny": 7.0}),
    ]
    out = evaluate_robustness(versions, metric="volumetric_productivity", sense="maximize")
    assert out["status"] == "ok"
    assert out["envelope_scenarios"] == ["s1_cloudy", "s2_mild", "s3_warm", "s4_sunny"]
    assert [r["id"] for r in out["ranking"]] == ["vB", "vA"]

    b_row, a_row = out["ranking"]
    assert b_row["rank"] == 1
    assert b_row["worst_case"] == 5.0
    assert b_row["worst_scenario_id"] == "s1_cloudy"
    assert b_row["best_case"] == 7.0
    assert b_row["best_scenario_id"] == "s4_sunny"
    assert b_row["mean"] == pytest.approx(6.0)
    # Sorted values for B: [5.0, 5.5, 6.5, 7.0]; n=4 -> pos(10)=0.3 -> 5.15; pos(50)=1.5 -> 6.0; pos(90)=2.7 -> 6.85
    assert b_row["p10"] == pytest.approx(5.15)
    assert b_row["p50"] == pytest.approx(6.0)
    assert b_row["p90"] == pytest.approx(6.85)
    assert b_row["spread"] == pytest.approx(2.0)
    assert b_row["fragility_ratio"] == pytest.approx(5.0 / 7.0)

    assert a_row["rank"] == 2
    # Sorted values for A: [1, 4, 7, 10]; pos(10)=0.3 -> 1.9; pos(50)=1.5 -> 5.5; pos(90)=2.7 -> 9.1
    assert a_row["p10"] == pytest.approx(1.9)
    assert a_row["p50"] == pytest.approx(5.5)
    assert a_row["p90"] == pytest.approx(9.1)
    assert a_row["fragility_ratio"] == pytest.approx(0.1)

    fragile = out["fragile_best"]
    assert fragile["detected"] is True
    assert fragile["best_day_version_id"] == "vA"
    assert fragile["best_day_value"] == 10.0
    assert fragile["best_day_scenario_id"] == "s4_sunny"
    assert fragile["best_day_worst_value"] == 1.0
    assert fragile["best_day_worst_scenario_id"] == "s1_cloudy"
    assert fragile["robust_version_id"] == "vB"
    assert fragile["robust_worst_value"] == 5.0
    assert "Aggressive" in fragile["summary"] and "Balanced" in fragile["summary"]


def test_no_fragile_winner_when_robust_leader_also_leads_best_day() -> None:
    versions = [
        _v("vA", "Dominant", {"s1": 6.0, "s2": 9.0}),
        _v("vB", "Weaker", {"s1": 3.0, "s2": 8.0}),
    ]
    out = evaluate_robustness(versions, metric="harvest_kg", sense="maximize")
    assert out["status"] == "ok"
    assert out["fragile_best"]["detected"] is False
    assert out["fragile_best"]["robust_version_id"] == "vA"


def test_minimize_sense_and_fragile_winner() -> None:
    # Minimize: lower is better. A has lowest best-case (1.0) but highest worst-case (10.0).
    versions = [
        _v("vA", "Spiky", {"s1": 1.0, "s2": 10.0}),
        _v("vB", "Steady", {"s1": 3.0, "s2": 4.0}),
    ]
    out = evaluate_robustness(versions, metric="volumetric_productivity", sense="minimize")
    assert out["status"] == "ok"
    assert [r["id"] for r in out["ranking"]] == ["vB", "vA"]
    b_row = out["ranking"][0]
    assert b_row["best_case"] == 3.0 and b_row["best_scenario_id"] == "s1"
    assert b_row["worst_case"] == 4.0 and b_row["worst_scenario_id"] == "s2"
    assert b_row["spread"] == pytest.approx(1.0)
    assert b_row["fragility_ratio"] == pytest.approx(3.0 / 4.0)
    assert out["fragile_best"]["detected"] is True
    assert out["fragile_best"]["best_day_version_id"] == "vA"
    assert out["fragile_best"]["robust_version_id"] == "vB"


def test_incomplete_versions_and_require_common_scenarios() -> None:
    versions = [
        _v("v1", "V1", {"s1": 2.0, "s2": 4.0, "s3": 6.0}),
        _v("v2", "V2", {"s1": 3.0, "s2": 3.5, "s3": 4.0}),
        _v("v3", "V3", {"s1": 5.0, "s2": 5.0}),  # missing s3
    ]
    strict = evaluate_robustness(versions, require_common_scenarios=True)
    assert strict["status"] == "ok"
    assert [r["id"] for r in strict["ranking"]] == ["v2", "v1"]
    assert len(strict["incomplete"]) == 1
    assert strict["incomplete"][0]["id"] == "v3"
    assert strict["incomplete"][0]["missing_scenarios"] == ["s3"]

    relaxed = evaluate_robustness(versions, require_common_scenarios=False)
    assert relaxed["status"] == "ok"
    assert [r["id"] for r in relaxed["ranking"]] == ["v3", "v2", "v1"]
    assert relaxed["incomplete"] == []
    assert relaxed["ranking"][0]["missing_scenarios"] == ["s3"]


def test_refusals() -> None:
    v2 = [_v("v1", "V1", {"s1": 1.0, "s2": 2.0}), _v("v2", "V2", {"s1": 1.5, "s2": 2.5})]

    r1 = evaluate_robustness(v2, metric="nope")
    assert r1["status"] == "refused" and r1["code"] == "unknown_metric"

    r2 = evaluate_robustness(v2, sense="sideways")
    assert r2["status"] == "refused" and r2["code"] == "unknown_sense"

    r3 = evaluate_robustness([_v("v1", "V1", {"s1": 1.0}), _v("v2", "V2", {"s1": 2.0})])
    assert r3["status"] == "refused" and r3["code"] == "too_few_scenarios"

    too_many_scenarios = {f"s{i}": float(i) for i in range(33)}
    r4 = evaluate_robustness([_v("v1", "V1", too_many_scenarios), _v("v2", "V2", too_many_scenarios)])
    assert r4["status"] == "refused" and r4["code"] == "too_many_scenarios"

    r5 = evaluate_robustness([_v("v1", "V1", {"s1": 1.0, "s2": 2.0})])
    assert r5["status"] == "refused" and r5["code"] == "too_few_comparable_versions"


# ---- 2. Route + SHA-256 verified manifests + Hermes view ----


def _write_dynamic_run(
    workspace_id: str,
    job_id: str,
    scenario_id: str,
    *,
    status: str = "succeeded",
    created_at: str = "2026-12-01T10:00:00Z",
    volumetric: float = 1.0,
    harvest_kg: float = 10.0,
    areal: float = 2.0,
    campaign_net: float | None = None,
    corrupt_manifest: bool = False,
) -> Path:
    job_dir = build_paths().data_root / "process_dynamic" / workspace_id / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "productivity": {
            "volumetric_kg_m3_day": volumetric,
            "harvest_kg": harvest_kg,
            "areal_kg_m2_day": areal,
        }
    }
    if campaign_net is not None:
        manifest["campaign"] = {
            "loops": {
                "loop_1": {
                    "summary": {
                        "mean_last_k_net_volumetric_productivity_kg_m3_day": campaign_net,
                    }
                }
            }
        }
    manifest_bytes = json.dumps(manifest, sort_keys=True).encode("utf-8")
    digest = hashlib.sha256(manifest_bytes).hexdigest()
    (job_dir / "manifest.json").write_bytes(b"{corrupt" if corrupt_manifest else manifest_bytes)
    job_record = {
        "job_id": job_id,
        "workspace_id": workspace_id,
        "scenario_id": scenario_id,
        "status": status,
        "created_at": created_at,
        "artifacts": {"manifest_sha256": digest},
    }
    (job_dir / "job.json").write_text(json.dumps(job_record), encoding="utf-8")
    return job_dir


def _snapshot() -> tuple[str, list[str]]:
    db = get_database_path()
    digest = hashlib.sha256(db.read_bytes())
    wal = db.with_name(db.name + "-wal")
    if wal.exists():
        digest.update(wal.read_bytes())
    root = build_paths().data_root
    listing = sorted(str(p.relative_to(root)) for p in root.rglob("*") if not p.name.endswith(("-wal", "-shm")))
    return digest.hexdigest(), listing


@pytest.fixture
def robustness_env():
    initialize_database()
    with TestClient(app) as client:
        project = client.post("/workspaces", json={"name": "RobustProj", "slug": "robust-proj"}).json()["id"]
        path = f"/workspaces/{project}/design-versions"
        created = client.post(
            path,
            json={"label": "Variant Robust", "expected_active_version_id": project, "mode": "empty"},
        )
        assert created.status_code == 201, created.text
        versions = created.json()["versions"]
        v_fragile = versions[0]  # active initial version
        v_robust = versions[1]

        ws_fragile = v_fragile["data_workspace_id"]
        ws_robust = v_robust["data_workspace_id"]

        # Older run for s_summer on fragile, superseded by newer run; plus a failed run that must be ignored.
        _write_dynamic_run(
            ws_fragile, "job_old", "s_summer",
            created_at="2026-12-01T08:00:00Z", volumetric=2.0, harvest_kg=20.0, areal=4.0, campaign_net=1.5,
        )
        _write_dynamic_run(
            ws_fragile, "job_new", "s_summer",
            created_at="2026-12-01T09:00:00Z", volumetric=8.0, harvest_kg=80.0, areal=16.0, campaign_net=7.5,
        )
        _write_dynamic_run(
            ws_fragile, "job_fail", "s_winter",
            status="failed", created_at="2026-12-01T12:00:00Z", volumetric=99.0,
        )
        _write_dynamic_run(
            ws_fragile, "job_win", "s_winter",
            created_at="2026-12-01T10:00:00Z", volumetric=1.0, harvest_kg=10.0, areal=2.0, campaign_net=0.8,
        )
        # Corrupt manifest for s_winter with newer timestamp -> must be skipped and counted.
        _write_dynamic_run(
            ws_fragile, "job_corrupt", "s_winter",
            created_at="2026-12-01T11:00:00Z", volumetric=50.0, corrupt_manifest=True,
        )

        # Robust version: steady across both scenarios.
        _write_dynamic_run(
            ws_robust, "job_r_sum", "s_summer",
            created_at="2026-12-01T09:00:00Z", volumetric=5.0, harvest_kg=50.0, areal=10.0, campaign_net=4.5,
        )
        _write_dynamic_run(
            ws_robust, "job_r_win", "s_winter",
            created_at="2026-12-01T10:00:00Z", volumetric=4.0, harvest_kg=40.0, areal=8.0, campaign_net=3.8,
        )

        yield {
            "client": client,
            "project": project,
            "url": f"{path}/robustness",
            "v_fragile": v_fragile,
            "v_robust": v_robust,
        }


def test_route_robustness_metrics_corrupt_skip_and_read_only(robustness_env) -> None:
    client = robustness_env["client"]
    url = robustness_env["url"]
    before = _snapshot()

    resp = client.post(url, json={"metric": "volumetric_productivity"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ok"
    assert body["unit"] == "kg/m3/day"
    assert body["skipped_corrupt_runs"] == 1
    assert body["available_scenarios"] == ["s_summer", "s_winter"]
    assert body["version_count"] == 2
    assert body["ranking"][0]["id"] == robustness_env["v_robust"]["id"]
    assert body["ranking"][0]["worst_case"] == 4.0
    assert body["ranking"][1]["best_case"] == 8.0
    assert body["fragile_best"]["detected"] is True
    assert body["fragile_best"]["robust_version_id"] == robustness_env["v_robust"]["id"]
    assert body["fragile_best"]["best_day_version_id"] == robustness_env["v_fragile"]["id"]

    # Check other metrics
    for metric, expected_unit in (
        ("harvest_kg", "kg"),
        ("areal_productivity", "kg/m2/day"),
        ("campaign_net_productivity", "kg/m3/day"),
    ):
        r = client.post(url, json={"metric": metric})
        assert r.status_code == 200, r.text
        assert r.json()["unit"] == expected_unit
        assert r.json()["fragile_best"]["detected"] is True

    # Read-only check
    assert _snapshot() == before


def test_route_404_and_422(robustness_env) -> None:
    client = robustness_env["client"]
    url = robustness_env["url"]
    other = client.post("/workspaces", json={"name": "Other", "slug": "other-r"}).json()["id"]

    assert client.post("/workspaces/nope/design-versions/robustness", json={}).status_code == 404
    assert client.post(url, json={"version_ids": [other]}).status_code == 404
    assert client.post(url, json={"write": True}).status_code == 422

    refused = client.post(url, json={"metric": "bad_metric"})
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "unknown_metric"


def _call(arguments: dict[str, Any], workspace_id: str) -> StructuredToolCall:
    now = datetime.now(UTC)
    session = AgentSessionRef(
        jarvis_thread_id="t",
        hermes_session_id="h",
        profile_id="isaac",
        workspace_id=workspace_id,
        generation=1,
        upstream_revision="r",
    )
    return StructuredToolCall(
        call_id=str(uuid4()),
        capability_id="jarvis.knowledge_read",
        grant_id="g",
        correlation_id="c",
        session_ref=session,
        arguments=arguments,
        requested_at=now,
        deadline_at=now + timedelta(seconds=60),
    )


def test_hermes_version_robustness_view(robustness_env) -> None:
    route = robustness_env["client"].post(
        robustness_env["url"],
        json={"metric": "harvest_kg", "require_common_scenarios": True},
    ).json()

    result, err = dispatch_knowledge_read_tool(
        _call(
            {
                "view": "version_robustness",
                "workspace_id": robustness_env["project"],
                "query": json.dumps({"metric": "harvest_kg", "require_common_scenarios": True}),
            },
            robustness_env["project"],
        ),
        robustness_env["project"],
        "tool_error",
    )
    assert result is not None, err
    assert result["view"] == "version_robustness"
    for key in ("ranking", "fragile_best", "incomplete", "message", "unit", "skipped_corrupt_runs"):
        assert result[key] == route[key]

    bad_json, code = dispatch_knowledge_read_tool(
        _call(
            {"view": "version_robustness", "workspace_id": robustness_env["project"], "query": "{bad"},
            robustness_env["project"],
        ),
        robustness_env["project"],
        "tool_error",
    )
    assert bad_json is None and code == "invalid_arguments"

    missing, code = dispatch_knowledge_read_tool(
        _call(
            {"view": "version_robustness", "workspace_id": robustness_env["project"], "version_ids": ["nope"]},
            robustness_env["project"],
        ),
        robustness_env["project"],
        "tool_error",
    )
    assert missing is None and code == "not_found"
