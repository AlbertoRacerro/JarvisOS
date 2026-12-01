"""Offline tests for spec 400 — EVIDENCE-DISTANCE-1."""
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
from app.modules.agents.hermes import knowledge_read_tool
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.ai.agent_contracts import (
    AgentSessionRef,
    CapabilityGrantRef,
    CapabilityScope,
    StructuredToolCall,
)
from app.modules.process_stack import draft
from app.modules.process_stack.draft_models import AddUnit, DraftQuantity, SetUnitParams
from app.modules.process_stack.pbr_unit import water_properties
from app.modules.process_stack.similarity import group_distance, nearest_validated, unit_groups

BASE = {
    "tube_inner_diameter": 0.05,
    "tube_length": 100.0,
    "tube_count": 4.0,
    "liquid_velocity": 0.25,
    "pump_efficiency": 60.0,
    "baffle_friction_multiplier": 1.0,
    "oxygen_kla": 0.002,
    "oxygen_saturation": 0.0075,
    "peak_par": 1500.0,
    "photoperiod": 50400.0,
    "diffuse_fraction": 0.0,
    "temperature_mean": 293.15,
    "temperature_amplitude": 3.0,
}
UNITS = {
    "tube_inner_diameter": "m",
    "tube_length": "m",
    "tube_count": "dimensionless",
    "liquid_velocity": "m/s",
    "pump_efficiency": "percent",
    "baffle_friction_multiplier": "dimensionless",
    "oxygen_kla": "1/s",
    "oxygen_saturation": "kg/m3",
    "peak_par": "umol/(m2.s)",
    "photoperiod": "s",
    "diffuse_fraction": "dimensionless",
    "temperature_mean": "K",
    "temperature_amplitude": "K",
}


def _groups(**changes: float) -> dict[str, Any]:
    params = {**BASE, **changes}
    return unit_groups(params, water_properties(params))


def _scaled_groups(factor: float, *, regime: str = "turbulent") -> dict[str, dict[str, Any]]:
    re_val = 5000.0 if regime == "turbulent" else 1000.0
    return {
        "reynolds": {"value": re_val * factor, "formula": "rho*v*D/mu", "regime": regime},
        "froude": {"value": 0.4 * factor, "formula": "v/sqrt(g*D)", "regime": None},
        "aspect_ratio": {"value": 2000.0 * factor, "formula": "L/D", "regime": None},
        "oxygen_removal_number": {"value": 0.8 * factor, "formula": "kLa*L/v", "regime": None},
    }


def _add_unit(
    workspace_id: str,
    draft_name: str,
    tag: str,
    omit: tuple[str, ...] = (),
    **changes: float,
) -> dict[str, Any]:
    values = {key: value for key, value in {**BASE, **changes}.items() if key not in omit}
    created = draft.create_draft(workspace_id, draft_name)
    return draft.patch(workspace_id, created["draft_id"], created["revision"], [
        AddUnit(op="add_unit", id="u1", type="PhotobioreactorT1", tag=tag, x=0, y=0),
        SetUnitParams(
            op="set_unit_params",
            unit="u1",
            values={key: DraftQuantity(value=value, unit=UNITS[key]) for key, value in values.items()},
        ),
    ])


def _insert_verdict(
    *,
    verdict_id: str,
    workspace_id: str,
    case_id: str,
    run_id: str = "bench_run_1",
    verdict: str = "pass",
    status: str = "accepted",
    deviation: float = 0.02,
) -> None:
    now = "2026-12-01T08:00:00Z"
    with open_sqlite_connection() as conn:
        conn.execute(
            """
            INSERT INTO case_verdicts (
                id, workspace_id, case_id, run_id, quantity, computed_value, computed_unit,
                published_value, published_unit, rel_tol, deviation, verdict, status,
                rationale, accepted_by, accepted_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'kLa', 0.002, '1/s', 0.002, '1/s', 0.1, ?, ?, ?, NULL, NULL, NULL, ?, ?)
            """,
            (verdict_id, workspace_id, case_id, run_id, deviation, verdict, status, now, now),
        )
        conn.commit()


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, str]:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    now = "2026-12-01T08:00:00Z"
    ids = {
        "project": "proj-1",
        "other": "proj-2",
        "v1": "ver-1",
        "v2": "ver-2",
        "foreign": "ver-foreign",
        "v1_ws": "ws-v1",
        "v2_ws": "ws-v2",
        "foreign_ws": "ws-foreign",
        "val_ws_1": "ws-val-1",
        "val_ws_2": "ws-val-2",
    }
    with open_sqlite_connection() as conn:
        for workspace_id, name, status in (
            ("proj-1", "Alpha", "active"),
            ("proj-2", "Beta", "active"),
            ("ws-v1", "Alpha v1", "design_version"),
            ("ws-v2", "Alpha v2", "design_version"),
            ("ws-foreign", "Beta v1", "design_version"),
            ("ws-val-1", "Validated Bench 1", "active"),
            ("ws-val-2", "Validated Bench 2", "active"),
        ):
            conn.execute(
                "INSERT INTO workspaces (id, name, slug, description, status, created_at, updated_at) "
                "VALUES (?, ?, ?, '', ?, ?, ?)",
                (workspace_id, name, f"slug-{workspace_id}", status, now, now),
            )
        for version, project, workspace_id, label, active in (
            ("ver-1", "proj-1", "ws-v1", "v1 active", 1),
            ("ver-2", "proj-1", "ws-v2", "v2 alt", 0),
            ("ver-foreign", "proj-2", "ws-foreign", "beta v1", 1),
        ):
            conn.execute(
                "INSERT INTO design_project_versions (id, project_id, data_workspace_id, parent_version_id, "
                "label, active, created_at, source_mode) VALUES (?, ?, ?, NULL, ?, ?, ?, 'empty')",
                (version, project, workspace_id, label, active, now),
            )
        conn.commit()
    return ids


def test_identical_unit_yields_zero_distance_and_near_validated() -> None:
    ref = _scaled_groups(1.0, regime="turbulent")
    dist = group_distance(ref, ref)
    assert dist["rms_log_distance"] == pytest.approx(0.0, abs=1e-12)
    assert dist["effective_factor"] == pytest.approx(1.0, abs=1e-12)
    assert dist["score"] == pytest.approx(1.0, abs=1e-12)
    assert dist["regime_changed"] is False
    assert dist["reliability"] == "near_validated"


def test_reliability_bands_and_extrapolation_messages() -> None:
    ref = _scaled_groups(1.0, regime="turbulent")

    near_res = nearest_validated(
        _scaled_groups(1.15, regime="turbulent"),
        [{"case_id": "C-1", "verdict_id": "cv-1", "workspace_name": "Bench", "unit": "D:PBR", "run_id": "r1",
          "deviation": 0.01, "groups": ref}],
    )
    assert near_res["reliability"] == "near_validated"
    assert near_res["regime_changed"] is False

    mod_res = nearest_validated(
        _scaled_groups(1.6, regime="turbulent"),
        [{"case_id": "C-1", "verdict_id": "cv-1", "workspace_name": "Bench", "unit": "D:PBR", "run_id": "r1",
          "deviation": 0.01, "groups": ref}],
    )
    assert mod_res["reliability"] == "moderate_extrapolation"
    assert mod_res["effective_factor"] == pytest.approx(1.6, rel=1e-9)

    far_cand = _scaled_groups(3.0, regime="turbulent")
    far_cand["aspect_ratio"]["value"] *= 4.0 / 3.0
    far_res = nearest_validated(
        far_cand,
        [{"case_id": "C-1", "verdict_id": "cv-1", "workspace_name": "Bench", "unit": "D:PBR", "run_id": "r1",
          "deviation": 0.01, "groups": ref}],
    )
    assert far_res["reliability"] == "extrapolated"
    assert far_res["largest_gap_group"] == "aspect_ratio"
    assert "aspect_ratio" in far_res["message"]

    regime_res = nearest_validated(
        _scaled_groups(1.05, regime="laminar"),
        [{"case_id": "C-1", "verdict_id": "cv-1", "workspace_name": "Bench", "unit": "D:PBR", "run_id": "r1",
          "deviation": 0.01, "groups": ref}],
    )
    assert regime_res["reliability"] == "extrapolated"
    assert regime_res["regime_changed"] is True
    assert regime_res["largest_gap_group"] == "reynolds"
    assert "regime change" in regime_res["message"]
    assert "reynolds" in regime_res["message"]
    assert "turbulent against laminar" in regime_res["message"]


def test_uncomparable_and_zero_values_and_empty_references() -> None:
    empty = nearest_validated(_scaled_groups(1.0), [])
    assert empty["reliability"] == "unvalidated"
    assert empty["score"] is None
    assert empty["rms_log_distance"] is None
    assert empty["effective_factor"] is None
    assert empty["nearest_case"] is None
    assert empty["group_distances"] == []
    assert "no validated cases" in empty["message"].lower()

    ref_zero = _scaled_groups(1.0)
    cand_zero = _scaled_groups(1.0)
    ref_zero["froude"]["value"] = 0.0
    cand_zero["froude"]["value"] = 0.0
    both_zero = group_distance(ref_zero, cand_zero)
    froude_row = next(r for r in both_zero["group_distances"] if r["group"] == "froude")
    assert froude_row["ratio"] == 1.0 and froude_row["log_distance"] == 0.0 and froude_row["comparable"] is True

    cand_pos = _scaled_groups(1.0)
    one_zero = group_distance(ref_zero, cand_pos)
    assert one_zero["rms_log_distance"] is None
    assert one_zero["effective_factor"] is None
    assert one_zero["score"] == 0.0
    assert one_zero["reliability"] == "extrapolated"
    assert one_zero["largest_gap_group"] == "froude"


def test_nearest_validated_picks_closer_and_ignores_non_accepted_or_fail(env: dict[str, str]) -> None:
    _add_unit(env["v1_ws"], "Loop", "PBR-1", liquid_velocity=0.25)  # turbulent Re ~ 12500
    # Validated case 1: close (0.28 m/s)
    _add_unit(env["val_ws_1"], "Bench1", "PBR-A", liquid_velocity=0.28)
    _insert_verdict(verdict_id="cv-close", workspace_id=env["val_ws_1"], case_id="case-close", verdict="pass", status="accepted")
    # Validated case 2: far (0.8 m/s)
    _add_unit(env["val_ws_2"], "Bench2", "PBR-B", liquid_velocity=0.80)
    _insert_verdict(verdict_id="cv-far", workspace_id=env["val_ws_2"], case_id="case-far", verdict="pass", status="accepted")
    # Ignored verdicts: exact match in v1_ws would tie at 0 if accepted+pass, but status/verdict disqualify them
    _insert_verdict(verdict_id="cv-rec", workspace_id=env["v1_ws"], case_id="case-recorded", verdict="pass", status="recorded")
    _insert_verdict(verdict_id="cv-sup", workspace_id=env["v1_ws"], case_id="case-superseded", verdict="pass", status="superseded")
    _insert_verdict(verdict_id="cv-fail", workspace_id=env["v1_ws"], case_id="case-fail", verdict="fail", status="accepted")

    with TestClient(app) as client:
        resp = client.get(f"/workspaces/{env['project']}/design-versions/evidence-distance")
        assert resp.status_code == 200
        body = resp.json()
        assert body["validated_case_count"] == 2
        assert body["overall_reliability"] == "near_validated"
        assert len(body["units"]) == 1
        assert body["units"][0]["nearest_case"]["case_id"] == "case-close"
        assert body["units"][0]["nearest_case"]["verdict_id"] == "cv-close"


def test_process_run_revision_snapshot_is_used_when_available(env: dict[str, str]) -> None:
    _add_unit(env["v1_ws"], "Loop", "PBR-1", liquid_velocity=0.25)
    created = _add_unit(env["val_ws_1"], "RunDraft", "PBR-R", liquid_velocity=0.25)
    run_id_hex = "a" * 32
    d_dir = draft.draft_dir(env["val_ws_1"], created["draft_id"])
    run_dir = d_dir / "runs" / run_id_hex
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(
        json.dumps({
            "run_id": run_id_hex,
            "action": "run",
            "status": "completed",
            "started_at": "2026-12-01T08:00:00Z",
            "draft_revision": created["revision"],
            "dwsim_version": "10.2.9",
            "mcp_sha256": "m",
            "process_fingerprint": "fp",
        }),
        encoding="utf-8",
    )
    # Mutate the draft head afterwards: the verdict must still read the run's exact revision (0.25 m/s -> distance 0).
    draft.patch(
        env["val_ws_1"],
        created["draft_id"],
        created["revision"],
        [SetUnitParams(op="set_unit_params", unit="u1", values={"liquid_velocity": DraftQuantity(value=0.02, unit="m/s")})],
    )
    _insert_verdict(
        verdict_id="cv-proc",
        workspace_id=env["val_ws_1"],
        case_id="case-proc",
        run_id=f"process:{created['draft_id']}:{run_id_hex}",
    )

    with TestClient(app) as client:
        resp = client.get(f"/workspaces/{env['project']}/design-versions/evidence-distance")
        assert resp.status_code == 200
        body = resp.json()
        assert body["units"][0]["rms_log_distance"] == pytest.approx(0.0, abs=1e-12)
        assert body["units"][0]["reliability"] == "near_validated"


def test_no_validated_cases_with_t1_unit_returns_200_unvalidated(env: dict[str, str]) -> None:
    _add_unit(env["v1_ws"], "Loop", "PBR-1")
    # Accepted passing verdict on a workspace without any PhotobioreactorT1 unit does not count.
    _insert_verdict(verdict_id="cv-no-t1", workspace_id=env["val_ws_1"], case_id="case-empty")

    with TestClient(app) as client:
        resp = client.get(f"/workspaces/{env['project']}/design-versions/evidence-distance")
        assert resp.status_code == 200
        body = resp.json()
        assert body["validated_case_count"] == 0
        assert body["overall_reliability"] == "unvalidated"
        assert "no validated cases" in body["message"].lower()
        assert body["units"][0]["reliability"] == "unvalidated"


def _digest(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.name.endswith(("-wal", "-shm"))
    }


def test_route_scoping_default_active_version_read_only_and_deterministic(env: dict[str, str]) -> None:
    _add_unit(env["v1_ws"], "Loop", "PBR-1", liquid_velocity=0.25)
    _add_unit(env["v2_ws"], "Loop", "PBR-2", liquid_velocity=0.03)
    _add_unit(env["val_ws_1"], "Bench", "PBR-B", liquid_velocity=0.25)
    _insert_verdict(verdict_id="cv-1", workspace_id=env["val_ws_1"], case_id="case-1")
    root = build_paths().data_root

    with TestClient(app) as client:
        before = _digest(root)
        r_default = client.get(f"/workspaces/{env['project']}/design-versions/evidence-distance")
        assert r_default.status_code == 200
        assert r_default.json()["version_id"] == env["v1"]
        assert r_default.json()["overall_reliability"] == "near_validated"
        assert _digest(root) == before

        # Byte-identical JSON on repeat
        r_repeat = client.get(f"/workspaces/{env['project']}/design-versions/evidence-distance")
        assert r_repeat.text == r_default.text
        assert str(root) not in r_default.text

        # Explicit version_id
        r_v2 = client.get(
            f"/workspaces/{env['project']}/design-versions/evidence-distance",
            params={"version_id": env["v2"]},
        )
        assert r_v2.status_code == 200
        assert r_v2.json()["version_id"] == env["v2"]
        assert r_v2.json()["overall_reliability"] == "extrapolated"

        # 404 cases
        assert client.get("/workspaces/nope/design-versions/evidence-distance").status_code == 404
        assert client.get(f"/workspaces/{env['v1_ws']}/design-versions/evidence-distance").status_code == 404
        assert (
            client.get(
                f"/workspaces/{env['project']}/design-versions/evidence-distance",
                params={"version_id": env["foreign"]},
            ).status_code
            == 404
        )


def test_hermes_view_matches_route_and_enforces_cloud_boundary(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    _add_unit(env["v1_ws"], "Loop", "PBR-1", liquid_velocity=0.25)
    _add_unit(env["val_ws_1"], "Bench", "PBR-B", liquid_velocity=0.25)
    secret_tok = "sk-" + "12345678901234567890"
    _insert_verdict(verdict_id="cv-1", workspace_id=env["val_ws_1"], case_id=f"case-{secret_tok}")

    now = datetime.now(UTC)
    call = StructuredToolCall(
        call_id=str(uuid4()),
        capability_id="jarvis.knowledge_read",
        grant_id="g",
        correlation_id="c",
        session_ref=AgentSessionRef(
            jarvis_thread_id="t",
            hermes_session_id="h",
            profile_id="isaac",
            workspace_id=env["project"],
            generation=1,
            upstream_revision="r",
        ),
        arguments={"view": "evidence_distance", "workspace_id": env["project"]},
        requested_at=now,
        deadline_at=now + timedelta(seconds=60),
    )

    monkeypatch.setattr(knowledge_read_tool, "is_local_route", lambda grant=None: True)
    local_res, err = dispatch_knowledge_read_tool(call, env["project"], "default_err")
    assert err == "default_err" and local_res is not None
    assert local_res["view"] == "evidence_distance"
    assert "[REDACTED_SECRET]" in local_res["message"]
    assert secret_tok not in json.dumps(local_res)

    with TestClient(app) as client:
        route = client.get(f"/workspaces/{env['project']}/design-versions/evidence-distance").json()
    assert local_res["overall_reliability"] == route["overall_reliability"]
    assert local_res["validated_case_count"] == route["validated_case_count"]
    assert local_res["units"][0]["score"] == route["units"][0]["score"]

    # Cloud route with secret in no_cloud mode withholds unit & redacts message + logs boundary event
    monkeypatch.setattr(knowledge_read_tool, "is_local_route", lambda grant=None: False)
    monkeypatch.setenv("JARVIS_CLOUD_IP_MODE", "no_cloud")
    cloud_grant = CapabilityGrantRef(
        grant_id="g",
        capability_id="jarvis.knowledge_read",
        issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id=env["project"], jarvis_thread_id="t"),
        constraints={"route_class": "cloud:anthropic", "is_local": False},
        issued_at=now,
        expires_at=now + timedelta(minutes=10),
    )
    cloud_res, _ = dispatch_knowledge_read_tool(call, env["project"], "default_err", grant=cloud_grant)
    assert cloud_res is not None
    assert cloud_res["egress_mode"] == "no_cloud"
    assert cloud_res["withheld_count"] >= 1
    assert cloud_res["units"] == []
    assert cloud_res["message"] == "[REDACTED]"

    # Bad version_id / missing version_id
    bad = StructuredToolCall(**{**call.model_dump(), "arguments": {"view": "evidence_distance", "version_id": ""}})
    assert dispatch_knowledge_read_tool(bad, env["project"], "default_err") == (None, "invalid_arguments")
    missing = StructuredToolCall(
        **{**call.model_dump(), "arguments": {"view": "evidence_distance", "version_id": env["foreign"]}}
    )
    assert dispatch_knowledge_read_tool(missing, env["project"], "default_err") == (None, "not_found")
