from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.core.paths import build_paths
from app.main import app
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.economics.models import CapexItem, EconomicsModelInput
from app.modules.economics.service import save_workspace_economics
from app.modules.environment import profiles
from app.modules.environment.site_compare import compare_site_profiles
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace


def _workspace(slug: str = "site-compare-413") -> str:
    initialize_database()
    return create_workspace(WorkspaceCreate(name="Site Compare 413", slug=slug)).id


def _create_site_profile(
    wid: str,
    *,
    name: str,
    site: dict[str, object],
    ghi: list[float],
    wind: list[float],
    extra_channels: dict[str, list[float]] | None = None,
) -> dict[str, object]:
    profiles.put_site(
        wid,
        site,
        expected_revision=(profiles.get_site(wid) or {}).get("revision", 0),
    )
    channels: dict[str, list[float | None]] = {
        "ghi": list(ghi),
        "wind_speed": list(wind),
    }
    if extra_channels:
        channels.update(extra_channels)
    return profiles.create_profile(
        wid,
        name=name,
        timestamps=["2026-06-01T10:00:00Z", "2026-06-01T11:00:00Z"],
        channels=channels,
        resolution_minutes=60,
        provenance={"kind": "test", "site_snapshot": site},
    )


def _write_dynamic_run(
    wid: str,
    *,
    draft_id: str,
    job_id: str,
    profile_id: str,
    finished_at: str,
    volumetric: float,
    harvest_kg: float,
    areal: float,
    campaign_net: float | None = None,
    corrupt_manifest: bool = False,
) -> None:
    job_dir: Path = build_paths().data_root / "process_dynamic" / wid / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, object] = {
        "forcing_profile_id": profile_id,
        "profile_refs": [{"profile_id": profile_id, "digest": profile_id}],
        "productivity": {
            "volumetric_kg_m3_day": volumetric,
            "harvest_kg": harvest_kg,
            "areal_kg_m2_day": areal,
        },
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
    manifest_bytes = json.dumps(manifest).encode("utf-8")
    (job_dir / "manifest.json").write_bytes(manifest_bytes)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    if corrupt_manifest:
        manifest_sha = "0" * 64
    record = {
        "job_id": job_id,
        "workspace_id": wid,
        "draft_id": draft_id,
        "status": "succeeded",
        "created_at": finished_at,
        "finished_at": finished_at,
        "artifacts": {"manifest_sha256": manifest_sha},
        "identity": {"profile_refs": [{"profile_id": profile_id, "digest": profile_id}]},
    }
    (job_dir / "job.json").write_text(json.dumps(record), encoding="utf-8")


def test_forcing_deltas_site_diff_and_honest_chain_without_runs() -> None:
    wid = _workspace("site-compare-forcing")
    base = _create_site_profile(
        wid,
        name="Site A",
        site={
            "name": "Site A",
            "latitude": 38.0,
            "longitude": 13.0,
            "elevation_m": 10.0,
            "timezone": "Europe/Rome",
            "water_body": "Synthetic Basin A",
        },
        ghi=[200.0, 400.0],
        wind=[0.0, 0.0],
        extra_channels={"sea_temperature": [290.0, 292.0]},
    )
    cand = _create_site_profile(
        wid,
        name="Site B",
        site={
            "name": "Site B",
            "latitude": 45.0,
            "longitude": 12.0,
            "elevation_m": 25.0,
            "timezone": "Europe/Rome",
            "water_body": "Synthetic Basin B",
        },
        ghi=[300.0, 600.0],
        wind=[2.0, 4.0],
    )

    result = compare_site_profiles(wid, str(base["profile_id"]), str(cand["profile_id"]))
    assert result["status"] == "ok"
    assert result["baseline_site"]["name"] == "Site A"
    assert result["candidate_site"]["name"] == "Site B"
    changed_fields = {c["field"] for c in result["site_changes"]}
    assert changed_fields == {"name", "latitude", "longitude", "elevation_m", "water_body"}

    ghi = result["forcing_channels"]["ghi"]
    assert ghi["baseline"]["mean"] == pytest.approx(300.0)
    assert ghi["candidate"]["mean"] == pytest.approx(450.0)
    assert ghi["mean_delta"] == pytest.approx(150.0)
    assert ghi["mean_relative_delta_pct"] == pytest.approx(50.0)
    assert ghi["peak_delta"] == pytest.approx(200.0)

    # Zero baseline yields None relative_delta_pct and ranks after finite pct deltas.
    wind = result["forcing_channels"]["wind_speed"]
    assert wind["mean_delta"] == pytest.approx(3.0)
    assert wind["mean_relative_delta_pct"] is None

    assert result["forcing_channels"]["sea_temperature"]["candidate"] is None
    assert result["forcing_channels"]["sea_temperature"]["mean_delta"] is None

    assert result["chain_status"]["forcing"]["status"] == "compared"
    assert result["chain_status"]["process"]["status"] == "rerun_required"
    assert result["chain_status"]["economics"]["status"] == "not_configured"
    assert result["chain_status"]["cfd"]["status"] == "not_coupled"
    assert result["chain_status"]["fem"]["status"] == "not_coupled"
    assert set(result["process"]["missing_profile_ids"]) == {
        str(base["profile_id"]),
        str(cand["profile_id"]),
    }

    assert [d["metric"] for d in result["ranked_deltas"]] == ["ghi", "wind_speed"]
    assert "Rerun required for: process." in result["summary"]


def test_paired_dynamic_runs_economics_ranking_and_http_route() -> None:
    wid = _workspace("site-compare-chain")
    base = _create_site_profile(
        wid,
        name="Baseline",
        site={
            "name": "Alpha",
            "latitude": 37.0,
            "longitude": 14.0,
            "elevation_m": 5.0,
            "timezone": "UTC",
            "water_body": None,
        },
        ghi=[400.0, 600.0],
        wind=[4.0, 6.0],
    )
    cand = _create_site_profile(
        wid,
        name="Candidate",
        site={
            "name": "Beta",
            "latitude": 37.0,
            "longitude": 14.0,
            "elevation_m": 5.0,
            "timezone": "UTC",
            "water_body": None,
        },
        ghi=[500.0, 700.0],
        wind=[4.0, 4.0],
    )
    save_workspace_economics(
        wid,
        EconomicsModelInput(
            capex_items=[
                CapexItem(
                    id="pbr-1",
                    name="PBR Array",
                    quantity=1.0,
                    unit_cost=10000.0,
                    lifetime_years=10,
                )
            ]
        ),
    )

    _write_dynamic_run(
        wid,
        draft_id="draft-1",
        job_id="job-base-1",
        profile_id=str(base["profile_id"]),
        finished_at="2026-06-02T10:00:00Z",
        volumetric=1.0,
        harvest_kg=100.0,
        areal=0.5,
        campaign_net=0.8,
    )
    _write_dynamic_run(
        wid,
        draft_id="draft-1",
        job_id="job-cand-1",
        profile_id=str(cand["profile_id"]),
        finished_at="2026-06-02T11:00:00Z",
        volumetric=1.5,
        harvest_kg=200.0,
        areal=0.75,
        campaign_net=1.2,
    )
    # Tampered manifest newer than valid run should be ignored safely.
    _write_dynamic_run(
        wid,
        draft_id="draft-1",
        job_id="job-cand-corrupt",
        profile_id=str(cand["profile_id"]),
        finished_at="2026-06-02T12:00:00Z",
        volumetric=99.0,
        harvest_kg=999.0,
        areal=99.0,
        corrupt_manifest=True,
    )

    client = TestClient(app)
    resp = client.post(
        f"/workspaces/{wid}/environment/compare-profiles",
        json={
            "baseline_profile_id": base["profile_id"],
            "candidate_profile_id": cand["profile_id"],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["chain_status"]["process"]["status"] == "compared"
    assert body["chain_status"]["economics"]["status"] == "compared"
    assert body["process"]["baseline_job_id"] == "job-base-1"
    assert body["process"]["candidate_job_id"] == "job-cand-1"
    assert body["process"]["metrics"]["harvest_kg"]["relative_delta_pct"] == pytest.approx(100.0)
    assert body["process"]["metrics"]["campaign_net_productivity"]["relative_delta_pct"] == pytest.approx(50.0)
    assert body["economics"]["unit_cost_eur_per_kg"]["relative_delta_pct"] == pytest.approx(-50.0)

    # Top ranked delta must be harvest_kg (+100%)
    assert body["ranked_deltas"][0]["domain"] == "process"
    assert body["ranked_deltas"][0]["metric"] == "harvest_kg"
    assert "process.harvest_kg (+100.00%)" in body["summary"]

    # Error cases: identical profiles -> 422; missing profile -> 404
    same_resp = client.post(
        f"/workspaces/{wid}/environment/compare-profiles",
        json={
            "baseline_profile_id": base["profile_id"],
            "candidate_profile_id": base["profile_id"],
        },
    )
    assert same_resp.status_code == 422

    missing_resp = client.post(
        f"/workspaces/{wid}/environment/compare-profiles",
        json={
            "baseline_profile_id": base["profile_id"],
            "candidate_profile_id": "sha256:" + "a" * 64,
        },
    )
    assert missing_resp.status_code == 404


def test_hermes_site_profile_compare_view() -> None:
    wid = _workspace("site-compare-hermes")
    # Fewer than 2 profiles -> refused
    p1 = _create_site_profile(
        wid,
        name="OnlyOne",
        site={
            "name": "One",
            "latitude": 40.0,
            "longitude": 10.0,
            "elevation_m": 0.0,
            "timezone": "UTC",
            "water_body": None,
        },
        ghi=[100.0, 200.0],
        wind=[1.0, 2.0],
    )
    call_auto = StructuredToolCall(
        call_id="call-1",
        grant_id="grant-1",
        correlation_id="corr-1",
        requested_at="2026-06-01T10:00:00Z",
        deadline_at="2026-06-01T10:05:00Z",
        capability_id="jarvis.knowledge_read",
        arguments={"view": "site_profile_compare", "workspace_id": wid},
    )
    refused, err = dispatch_knowledge_read_tool(call_auto, wid, "read_failed")
    assert refused is not None
    assert refused["status"] == "refused"
    assert refused["code"] == "too_few_profiles"

    p2 = _create_site_profile(
        wid,
        name="Second",
        site={
            "name": "Two",
            "latitude": 41.0,
            "longitude": 11.0,
            "elevation_m": 10.0,
            "timezone": "UTC",
            "water_body": None,
        },
        ghi=[200.0, 400.0],
        wind=[2.0, 4.0],
    )
    res_auto, err = dispatch_knowledge_read_tool(call_auto, wid, "read_failed")
    assert res_auto is not None
    assert res_auto["status"] == "ok"
    assert res_auto["view"] == "site_profile_compare"

    call_explicit = StructuredToolCall(
        call_id="call-2",
        grant_id="grant-1",
        correlation_id="corr-1",
        requested_at="2026-06-01T10:00:00Z",
        deadline_at="2026-06-01T10:05:00Z",
        capability_id="jarvis.knowledge_read",
        arguments={
            "view": "site_profile_compare",
            "workspace_id": wid,
            "query": f"baseline={p1['profile_id']};candidate={p2['profile_id']}",
        },
    )
    res_exp, err = dispatch_knowledge_read_tool(call_explicit, wid, "read_failed")
    assert res_exp is not None
    assert res_exp["baseline_profile_id"] == p1["profile_id"]
    assert res_exp["candidate_profile_id"] == p2["profile_id"]
    assert res_exp["forcing_channels"]["ghi"]["mean_relative_delta_pct"] == pytest.approx(100.0)
