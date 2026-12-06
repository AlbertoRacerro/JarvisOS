"""Acceptance tests for dynamic runs in case comparison and verdicts (spec 441)."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.bootstrap import initialize_storage
from app.core.database import open_sqlite_connection
from app.core.paths import build_paths
from app.main import create_app
from app.modules.engineering.process_run_values import (
    _quantity_from_dynamic_manifest,
    newest_dynamic_run_value,
    parse_dynamic_reference,
    resolve_dynamic_run_reference,
)
from app.modules.engineering.readiness_board import compute_readiness_board
from app.modules.process_stack import draft
from app.modules.process_stack.draft_models import AddStream, AddUnit, SetThermo

NOW = "2026-12-06T00:00:00Z"


@pytest.fixture(autouse=True)
def initialized_storage(isolated_data_root: None) -> None:
    initialize_storage(seed_default=True)


def _client() -> TestClient:
    return TestClient(create_app())


def _workspace(slug: str = "zephyr") -> str:
    workspace_id = str(uuid.uuid4())
    with open_sqlite_connection() as connection:
        connection.execute(
            "INSERT INTO workspaces (id, name, slug, description, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'Test workspace', 'active', ?, ?)",
            (workspace_id, f"Workspace {slug}", slug, NOW, NOW),
        )
        connection.commit()
    return workspace_id


def _process_draft(workspace_id: str, name: str = "Linea 1") -> dict[str, Any]:
    state = draft.create_draft(workspace_id, name)
    return draft.patch(
        workspace_id,
        state["draft_id"],
        state["revision"],
        [
            SetThermo(op="set_thermo", compounds=["Water"], property_package="NRTL"),
            AddUnit(op="add_unit", id="pump", type="Pump", tag="Pump1", x=100, y=100),
            AddStream(op="add_stream", id="feed", tag="Feed", x=0, y=100),
        ],
    )


def _record_dynamic_job(
    workspace_id: str,
    draft_id: str,
    *,
    job_id: str | None = None,
    scenario_id: str = "scenario-1",
    status: str = "succeeded",
    created_at: str = "2026-12-06T01:00:00Z",
    started_at: str = "2026-12-06T01:00:01Z",
    finished_at: str | None = "2026-12-06T01:01:00Z",
    manifest: dict[str, Any] | None = None,
    tamper_manifest: bool = False,
) -> str:
    jid = job_id or str(uuid.uuid4())
    directory = build_paths().data_root / "process_dynamic" / workspace_id / jid
    directory.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "job_id": jid,
        "workspace_id": workspace_id,
        "draft_id": draft_id,
        "scenario_id": scenario_id,
        "status": status,
        "progress": 1.0 if status == "succeeded" else 0.5,
        "created_at": created_at,
        "started_at": started_at,
    }
    if finished_at is not None:
        record["finished_at"] = finished_at
    if manifest is not None:
        manifest_path = directory / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
        digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        if tamper_manifest:
            manifest_path.write_text(json.dumps({**manifest, "tampered": True}), encoding="utf-8")
        record["artifacts"] = {"manifest_sha256": digest}
    (directory / "job.json").write_text(json.dumps(record), encoding="utf-8")
    return jid


def _case_file(
    tmp_path: Path,
    quantity: str,
    value: float,
    unit: str,
    *,
    rel_tol: float = 0.05,
    case_id: str = "dynamic_case",
) -> Path:
    path = tmp_path / f"case-{case_id}-{quantity.replace('.', '_')}.toml"
    path.write_text(
        f"""
[[cases]]
id = "{case_id}"
title = "Dynamic Case"
workspace = "zephyr"
source_title = "Study"
[cases.compare]
quantity = "{quantity}"
value = {value}
unit = "{unit}"
rel_tol = {rel_tol}
""",
        encoding="utf-8",
    )
    return path


def _record_converged_process_run(workspace_id: str, state: dict[str, Any], *, run_id: str) -> str:
    directory = draft.draft_dir(workspace_id, state["draft_id"])
    run: dict[str, Any] = {
        "run_id": run_id,
        "draft_id": state["draft_id"],
        "draft_revision": state["revision"],
        "action": "run",
        "status": "completed",
        "started_at": "2026-12-06T02:00:00+00:00",
        "streams": {
            "Feed": {
                "mass_flow_kg_s": 1.0,
                "mass_fractions": {"Water": 1.0},
            }
        },
        "units": {},
    }
    document = draft.load_revision(directory, state["revision"])["document"]
    run["outcome"] = draft.run_outcome(run, document)
    assert run["outcome"]["state"] == "converged"
    draft.record_run(directory, run)
    return run_id


def _create_bench_run(workspace_id: str, run_id: str, quantity: str, value: float, unit: str) -> None:
    directory = build_paths().workspaces_dir / workspace_id / "engineering" / "bench" / run_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "result.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "status": "complete",
                "verdict": "usable",
                "completed_at": NOW,
                "outputs": [{"name": quantity, "value": {"value": value, "unit": unit}}],
            }
        ),
        encoding="utf-8",
    )


def test_criterion_1_verified_succeeded_dynamic_run_turns_calcolo_green(
    isolated_data_root: None, tmp_path: Path
) -> None:
    workspace_id = _workspace()
    state = _process_draft(workspace_id)
    case_path = _case_file(tmp_path, "volumetric_productivity", 0.5, "g/(L*d)")

    # Failed, running, and tampered-manifest dynamic runs must leave Calcolo red.
    _record_dynamic_job(workspace_id, state["draft_id"], status="failed", manifest={"productivity": {}})
    _record_dynamic_job(workspace_id, state["draft_id"], status="running", finished_at=None)
    _record_dynamic_job(
        workspace_id,
        state["draft_id"],
        status="succeeded",
        manifest={"productivity": {"volumetric_kg_m3_day": 0.5}},
        tamper_manifest=True,
    )
    red_board = compute_readiness_board(case_files=(case_path,))
    assert red_board.cases[0].steps["run"].status == "red"
    assert red_board.cases[0].steps["compare"].status == "red"

    # A succeeded, SHA-256 verified dynamic run turns Calcolo green.
    _record_dynamic_job(
        workspace_id,
        state["draft_id"],
        status="succeeded",
        manifest={"productivity": {"volumetric_kg_m3_day": 0.5}},
    )
    green_board = compute_readiness_board(case_files=(case_path,))
    assert green_board.cases[0].steps["run"].status == "green"


def test_criterion_2_confronto_converts_units_checks_tolerance_and_sets_label(
    isolated_data_root: None, tmp_path: Path
) -> None:
    workspace_id = _workspace()
    state = _process_draft(workspace_id, "Linea 1")
    job_id = _record_dynamic_job(
        workspace_id,
        state["draft_id"],
        scenario_id="scenario-1",
        manifest={
            "productivity": {
                "volumetric_kg_m3_day": 0.5,
                "areal_kg_m2_day": 0.025,
                "harvest_kg": 12.0,
            }
        },
    )
    reference = f"dynamic:{state['draft_id']}:{job_id}"

    # volumetric_productivity: 0.5 kg/(m^3*d) == 0.5 g/(L*d) -> green within tol
    vol_case = _case_file(tmp_path, "volumetric_productivity", 0.5, "g/(L*d)", rel_tol=0.05)
    board = compute_readiness_board(case_files=(vol_case,))
    step = board.cases[0].steps["compare"]
    assert step.status == "green"
    assert step.comparison is not None
    assert step.comparison.run_id == reference
    assert step.comparison.run_label == 'Dinamica "Linea 1" (scenario-1)'
    assert step.comparison.computed.value == pytest.approx(0.5)
    assert step.comparison.computed.unit == "kg/(m^3*d)"
    assert step.comparison.computed_in_published_unit == pytest.approx(0.5)
    assert os.environ["JARVISOS_DATA_ROOT"] not in json.dumps(board.model_dump())

    # areal_productivity: 0.025 kg/(m^2*d) == 25.0 g/(m^2*d) -> green within tol, red out of tol
    areal_green_case = _case_file(tmp_path, "areal_productivity", 25.0, "g/(m^2*d)", rel_tol=0.05)
    areal_green_board = compute_readiness_board(case_files=(areal_green_case,))
    areal_step = areal_green_board.cases[0].steps["compare"]
    assert areal_step.status == "green"
    assert areal_step.comparison is not None
    assert areal_step.comparison.computed_in_published_unit == pytest.approx(25.0)

    areal_red_case = _case_file(tmp_path, "areal_productivity", 10.0, "g/(m^2*d)", rel_tol=0.05)
    areal_red_board = compute_readiness_board(case_files=(areal_red_case,))
    assert areal_red_board.cases[0].steps["compare"].status == "red"
    assert areal_red_board.cases[0].steps["compare"].reason == "out_of_tolerance"


def test_criterion_2_newest_ordering_and_label_fallbacks(isolated_data_root: None) -> None:
    workspace_id = _workspace()
    state = _process_draft(workspace_id, "   ")
    older_job = _record_dynamic_job(
        workspace_id,
        state["draft_id"],
        scenario_id="scen-old",
        finished_at="2026-12-06T01:00:00Z",
        manifest={"productivity": {"harvest_kg": 5.0}},
    )
    newer_job = _record_dynamic_job(
        workspace_id,
        state["draft_id"],
        scenario_id="scen-new",
        finished_at="2026-12-06T03:00:00Z",
        manifest={"productivity": {"harvest_kg": 9.0}},
    )
    assert older_job != newer_job
    resolved = newest_dynamic_run_value(workspace_id, "harvest_kg")
    assert resolved is not None
    ref, label, val, unit = resolved
    assert ref == f"dynamic:{state['draft_id']}:{newer_job}"
    assert label == "Dinamica (scen-new)"
    assert val == pytest.approx(9.0)
    assert unit == "kg"


def test_criterion_3_case_verdicts_dynamic_reference_and_errors(isolated_data_root: None) -> None:
    with _client() as client:
        workspace_id = _workspace()
        state = _process_draft(workspace_id, "Linea Dinamica")
        draft_id = state["draft_id"]

        base_payload = {
            "case_id": "dynamic_case",
            "quantity": "volumetric_productivity",
            "published_value": 0.5,
            "published_unit": "g/(L*d)",
            "rel_tol": 0.05,
        }

        # Malformed and missing references -> 404 run_not_found
        for bad_ref in (
            "dynamic:not-a-uuid:not-a-uuid",
            f"dynamic:{draft_id}:{uuid.uuid4()}",
        ):
            res = client.post(
                f"/workspaces/{workspace_id}/engineering/case-verdicts",
                json={**base_payload, "run_id": bad_ref},
            )
            assert res.status_code == 404
            assert res.json()["detail"]["code"] == "run_not_found"

        # Non-succeeded job -> 422 run_not_usable
        failed_id = _record_dynamic_job(
            workspace_id,
            draft_id,
            status="failed",
            manifest={"productivity": {"volumetric_kg_m3_day": 0.5}},
        )
        res_failed = client.post(
            f"/workspaces/{workspace_id}/engineering/case-verdicts",
            json={**base_payload, "run_id": f"dynamic:{draft_id}:{failed_id}"},
        )
        assert res_failed.status_code == 422
        assert res_failed.json()["detail"]["code"] == "run_not_usable"

        # Tampered manifest -> 422 run_not_usable
        tampered_id = _record_dynamic_job(
            workspace_id,
            draft_id,
            status="succeeded",
            manifest={"productivity": {"volumetric_kg_m3_day": 0.5}},
            tamper_manifest=True,
        )
        res_tampered = client.post(
            f"/workspaces/{workspace_id}/engineering/case-verdicts",
            json={**base_payload, "run_id": f"dynamic:{draft_id}:{tampered_id}"},
        )
        assert res_tampered.status_code == 422
        assert res_tampered.json()["detail"]["code"] == "run_not_usable"

        # Valid succeeded job -> 201 pass / fail, 422 run_lacks_quantity, 422 unit_mismatch
        good_id = _record_dynamic_job(
            workspace_id,
            draft_id,
            status="succeeded",
            manifest={"productivity": {"volumetric_kg_m3_day": 0.5}},
        )
        good_ref = f"dynamic:{draft_id}:{good_id}"

        res_lacks = client.post(
            f"/workspaces/{workspace_id}/engineering/case-verdicts",
            json={**base_payload, "run_id": good_ref, "quantity": "areal_productivity"},
        )
        assert res_lacks.status_code == 422
        assert res_lacks.json()["detail"]["code"] == "run_lacks_quantity"

        res_mismatch = client.post(
            f"/workspaces/{workspace_id}/engineering/case-verdicts",
            json={**base_payload, "run_id": good_ref, "published_unit": "s"},
        )
        assert res_mismatch.status_code == 422
        assert res_mismatch.json()["detail"]["code"] == "unit_mismatch"

        res_pass = client.post(
            f"/workspaces/{workspace_id}/engineering/case-verdicts",
            json={**base_payload, "run_id": good_ref},
        )
        assert res_pass.status_code == 201
        assert res_pass.json()["run_id"] == good_ref
        assert res_pass.json()["verdict"] == "pass"

        res_fail = client.post(
            f"/workspaces/{workspace_id}/engineering/case-verdicts",
            json={**base_payload, "run_id": good_ref, "published_value": 1.0},
        )
        assert res_fail.status_code == 201
        assert res_fail.json()["verdict"] == "fail"


def test_criterion_4_bench_and_process_runs_keep_precedence_over_dynamic(
    isolated_data_root: None, tmp_path: Path
) -> None:
    workspace_id = _workspace()
    state = _process_draft(workspace_id, "Linea Precedence")
    _record_dynamic_job(
        workspace_id,
        state["draft_id"],
        manifest={"productivity": {"volumetric_kg_m3_day": 0.5}},
    )
    _record_converged_process_run(workspace_id, state, run_id="a" * 32)
    case_water = _case_file(tmp_path, "water_input", 3600.0, "kg/h", case_id="prec")

    # Steady-state process run takes precedence over dynamic (if it carries the quantity).
    proc_board = compute_readiness_board(case_files=(case_water,))
    proc_cmp = proc_board.cases[0].steps["compare"].comparison
    assert proc_cmp is not None
    assert proc_cmp.run_id == f"process:{state['draft_id']}:{'a' * 32}"

    # Bench run takes precedence over both steady-state process and dynamic runs.
    _create_bench_run(workspace_id, "bench_first", "water_input", 3600.0, "kg/h")
    bench_board = compute_readiness_board(case_files=(case_water,))
    bench_cmp = bench_board.cases[0].steps["compare"].comparison
    assert bench_cmp is not None
    assert bench_cmp.run_id == "bench_first"


def test_criterion_5_dotted_loop_and_campaign_quantities_and_guards(isolated_data_root: None) -> None:
    assert parse_dynamic_reference("dynamic:not-uuid:123") is None
    uid1, uid2 = str(uuid.uuid4()), str(uuid.uuid4())
    assert parse_dynamic_reference(f"dynamic:{uid1}:{uid2}") == (uid1, uid2)

    manifest = {
        "productivity": {
            "volumetric_kg_m3_day": 0.4,
            "areal_kg_m2_day": 0.02,
            "harvest_kg": 8.0,
        },
        "productivity_loop": {
            "loop_a": {"volumetric_kg_m3_day": 0.6, "harvest_kg": 12.0, "areal_kg_m2_day": 0.03},
        },
        "campaign": {
            "loop_a": {"summary": {"mean_last_k_net_volumetric_productivity_kg_m3_day": 0.35}},
        },
    }

    assert _quantity_from_dynamic_manifest(manifest, "productivity.volumetric_kg_m3_day") == (0.4, "kg/(m^3*d)")
    assert _quantity_from_dynamic_manifest(manifest, "productivity.areal_kg_m2_day") == (0.02, "kg/(m^2*d)")
    assert _quantity_from_dynamic_manifest(manifest, "productivity.harvest_kg") == (8.0, "kg")
    assert _quantity_from_dynamic_manifest(manifest, "productivity_loop.loop_a.volumetric_kg_m3_day") == (
        0.6,
        "kg/(m^3*d)",
    )
    assert _quantity_from_dynamic_manifest(manifest, "productivity_loop.loop_a.harvest_kg") == (12.0, "kg")
    assert _quantity_from_dynamic_manifest(manifest, "productivity_loop.loop_a.areal_kg_m2_day") is None
    assert _quantity_from_dynamic_manifest(manifest, "campaign_net_productivity") == (0.35, "kg/(m^3*d)")

    # Multi-loop campaign is ambiguous -> None
    multi_campaign = {
        "campaign": {
            "loop_a": {"summary": {"mean_last_k_net_volumetric_productivity_kg_m3_day": 0.35}},
            "loop_b": {"summary": {"mean_last_k_net_volumetric_productivity_kg_m3_day": 0.45}},
        }
    }
    assert _quantity_from_dynamic_manifest(multi_campaign, "campaign_net_productivity") is None

    # Booleans and non-finite floats must be rejected
    bad_manifest = {
        "productivity": {
            "volumetric_kg_m3_day": True,
            "areal_kg_m2_day": float("nan"),
            "harvest_kg": float("inf"),
        }
    }
    assert _quantity_from_dynamic_manifest(bad_manifest, "volumetric_productivity") is None
    assert _quantity_from_dynamic_manifest(bad_manifest, "areal_productivity") is None
    assert _quantity_from_dynamic_manifest(bad_manifest, "harvest_kg") is None

    # resolve_dynamic_run_reference returns run_not_found for unknown workspace/draft/job
    assert resolve_dynamic_run_reference("nonexistent_ws", f"dynamic:{uid1}:{uid2}", "harvest_kg") == (
        "run_not_found",
        None,
    )
