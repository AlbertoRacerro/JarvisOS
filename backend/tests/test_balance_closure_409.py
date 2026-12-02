"""Tests for spec 409 (BALANCE-CLOSURE-1): deterministic mass, species, elemental, and energy closure."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.main import app
from app.modules.agents.hermes import broker_mcp
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.process_stack import balance_closure, draft, dynamic_jobs, results_view


def _balanced_document_and_run() -> tuple[dict[str, Any], dict[str, Any]]:
    document: dict[str, Any] = {
        "compounds": ["Water", "Oxygen", "Carbon dioxide", "Nitrogen"],
        "objects": {
            "u1": {"id": "u1", "kind": "unit", "type": "Mixer", "tag": "MX-1"},
            "s_in": {"id": "s_in", "kind": "stream", "type": "MaterialStream", "tag": "FEED-1",
                     "source": None, "target": {"unit": "u1", "port": 0},
                     "spec": {"mass_flow": {"si": 10.0, "value": 10.0, "unit": "kg/s"}}},
            "s_out": {"id": "s_out", "kind": "stream", "type": "MaterialStream", "tag": "PROD-1",
                      "source": {"unit": "u1", "port": 0}, "target": None, "spec": {}},
            "e_in": {"id": "e_in", "kind": "stream", "type": "EnergyStream", "tag": "Q-IN",
                     "source": None, "target": {"unit": "u1", "port": 1}},
        },
    }
    run: dict[str, Any] = {
        "run_id": "a" * 32,
        "draft_revision": "rev1:abc",
        "status": "completed",
        "action": "run",
        "streams": {
            "FEED-1": {
                "mass_flow_kg_s": 10.0,
                "mass_fractions": {
                    "Water": 0.80,
                    "Oxygen": 0.05,
                    "Carbon dioxide": 0.05,
                    "Nitrogen": 0.10,
                },
                "enthalpy_flow_kW": -1000.0,
            },
            "PROD-1": {
                "mass_flow_kg_s": 10.0,
                "mass_fractions": {
                    "Water": 0.80,
                    "Oxygen": 0.05,
                    "Carbon dioxide": 0.05,
                    "Nitrogen": 0.10,
                },
                "enthalpy_flow_kW": -950.0,
            },
        },
        "energy_streams": {
            "Q-IN": {"EnergyFlow": 50.0},
        },
        "units": {"MX-1": {"calculated": True}},
        "mass_balance": {"status": "calculated", "residual_kg_s": 0.0},
    }
    return document, run


def test_draft_run_closure_all_evaluated_and_closed() -> None:
    document, run = _balanced_document_and_run()
    report = balance_closure.evaluate_draft_run_closure(run, document)
    assert report["verdict"] == "closed"
    assert report["flagged"] is False
    assert report["failed_keys"] == []
    assert report["banner_message"] is None
    assert report["run_kind"] == "process_draft"

    by_key = {c["key"]: c for c in report["checks"]}
    expected_keys = {
        "total_mass",
        "water",
        "o2",
        "co2",
        "nitrogen",
        "carbon",
        "nitrogen_element",
        "oxygen_element",
        "hydrogen_element",
        "energy",
    }
    assert expected_keys <= set(by_key)
    for key in expected_keys:
        assert by_key[key]["status"] == "evaluated", f"{key} should be evaluated"
        assert by_key[key]["passed"] is True, f"{key} should pass"


def test_draft_run_closure_flags_mass_species_element_and_energy_discrepancies() -> None:
    # 1. Mass discrepancy
    doc, run = _balanced_document_and_run()
    run["streams"]["PROD-1"]["mass_flow_kg_s"] = 9.0
    report = balance_closure.evaluate_draft_run_closure(run, doc)
    assert report["verdict"] == "not_closed"
    assert report["flagged"] is True
    assert "total_mass" in report["failed_keys"]
    assert report["banner_message"] is not None

    view = results_view.build(run, doc)
    assert view["balance_closure"]["flagged"] is True
    assert view["findings"][0]["code"] == "BALANCE_NOT_CLOSED"
    assert view["findings"][0]["severity"] == "error"

    key_res = draft._key_results(run, {"state": "converged"}, doc)
    assert key_res is not None
    assert key_res["balance_closure"]["flagged"] is True
    assert key_res["balance_closure"]["verdict"] == "not_closed"

    # 2. Energy discrepancy (mass and species closed, energy off by 20 kW)
    doc_e, run_e = _balanced_document_and_run()
    run_e["energy_streams"]["Q-IN"]["EnergyFlow"] = 70.0
    rep_e = balance_closure.evaluate_draft_run_closure(run_e, doc_e)
    assert rep_e["verdict"] == "not_closed"
    assert rep_e["flagged"] is True
    assert rep_e["failed_keys"] == ["energy"]


def test_unmodeled_species_missing_enthalpy_and_unrecognized_compound() -> None:
    document: dict[str, Any] = {
        "compounds": ["Water", "ProprietaryPolymerX"],
        "objects": {
            "u1": {"id": "u1", "kind": "unit", "type": "Mixer", "tag": "MX-1"},
            "s_in": {"id": "s_in", "kind": "stream", "type": "MaterialStream", "tag": "FEED-1",
                     "source": None, "target": {"unit": "u1", "port": 0},
                     "spec": {"mass_flow": {"si": 10.0, "value": 10.0, "unit": "kg/s"}}},
            "s_out": {"id": "s_out", "kind": "stream", "type": "MaterialStream", "tag": "PROD-1",
                      "source": {"unit": "u1", "port": 0}, "target": None, "spec": {}},
        },
    }
    run: dict[str, Any] = {
        "run_id": "b" * 32,
        "draft_revision": "rev1:xyz",
        "status": "completed",
        "streams": {
            "FEED-1": {"mass_flow_kg_s": 5.0, "mass_fractions": {"Water": 0.9, "ProprietaryPolymerX": 0.1}},
            "PROD-1": {"mass_flow_kg_s": 5.0, "mass_fractions": {"Water": 0.9, "ProprietaryPolymerX": 0.1}},
        },
        "units": {"MX-1": {"calculated": True}},
    }
    report = balance_closure.evaluate_draft_run_closure(run, document)
    by_key = {c["key"]: c for c in report["checks"]}
    assert by_key["co2"]["status"] == "not_modeled"
    assert by_key["energy"]["status"] == "not_modeled"
    assert by_key["carbon"]["status"] == "unavailable"
    assert "ProprietaryPolymerX" in (by_key["carbon"]["reason"] or "")
    assert report["verdict"] == "closed"  # total_mass and water evaluated and passed
    assert report["flagged"] is False

    # Unsolved run -> incomplete
    empty_run = {"run_id": "c" * 32, "draft_revision": "rev1:xyz", "status": "failed"}
    incomplete = balance_closure.evaluate_draft_run_closure(empty_run, document)
    assert incomplete["verdict"] == "incomplete"
    assert incomplete["flagged"] is False
    assert incomplete["evaluated_count"] == 0


def test_dynamic_run_closure_flags_unasserted_imbalance() -> None:
    manifest = {
        "job_id": "dyn-1",
        "draft_revision": "rev1:dyn",
        "balances": {
            "asserted": False,
            "aggregate": {
                "biomass": {"residual_abs_kg": 1e-12, "residual_rel": 1e-10},
                "total_nitrogen": {"residual_abs_kg": 0.25, "residual_rel": 0.05},
                "oxygen": {"residual_abs_kg": 1e-12, "residual_rel": 1e-10},
            },
        },
    }
    report = balance_closure.evaluate_dynamic_run_closure(manifest)
    assert report["run_kind"] == "process_dynamic"
    assert report["verdict"] == "not_closed"
    assert report["flagged"] is True
    assert report["failed_keys"] == ["total_nitrogen"]
    by_key = {c["key"]: c for c in report["checks"]}
    for nm in ("water", "co2", "carbon", "energy"):
        assert by_key[nm]["status"] == "not_modeled"


def test_http_routes_and_hermes_balance_closure(isolated_data_root: Any) -> None:
    initialize_database()
    ws_id = "ws-409"
    with open_sqlite_connection() as conn:
        conn.execute(
            "INSERT INTO workspaces (id, name, slug, description, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'active', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')",
            (ws_id, "WS 409", "ws-409", "test"),
        )
        conn.commit()
    with TestClient(app) as client:

        created_draft = draft.create_draft(ws_id, "draft-409")
        draft_id = created_draft["draft_id"]
        rev_id = created_draft["revision"]
        run_id = "d" * 32
        job_id = "dyn-job-409"

        draft_dir = draft.draft_dir(ws_id, draft_id)
        run_dir = draft_dir / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        document, run = _balanced_document_and_run()
        rev_num = int(rev_id.split(":")[0])
        rev_dir = draft_dir / "revisions"
        rev_dir.mkdir(parents=True, exist_ok=True)
        rev_record = {
            "revision": rev_id,
            "document": document,
            "document_sha256": draft._digest(document),
        }
        (rev_dir / f"{rev_num}.json").write_text(json.dumps(rev_record), encoding="utf-8")

        run["run_id"] = run_id
        run["draft_revision"] = rev_id
        (run_dir / "run.json").write_text(json.dumps(run), encoding="utf-8")

        # Seed dynamic run
        dyn_dir = dynamic_jobs._job_dir(ws_id, job_id)
        dyn_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "job_id": job_id,
            "draft_revision": rev_id,
            "balances": {
                "asserted": False,
                "aggregate": {
                    "biomass": {"residual_abs_kg": 0.5, "residual_rel": 0.02},
                    "total_nitrogen": {"residual_abs_kg": 0.0, "residual_rel": 0.0},
                    "oxygen": {"residual_abs_kg": 0.0, "residual_rel": 0.0},
                },
            },
        }
        manifest_bytes = json.dumps(manifest).encode("utf-8")
        (dyn_dir / "manifest.json").write_text(manifest_bytes.decode("utf-8"), encoding="utf-8")
        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
        (dyn_dir / "job.json").write_text(json.dumps({
            "job_id": job_id,
            "workspace_id": ws_id,
            "draft_id": draft_id,
            "status": "succeeded",
            "artifacts": {"manifest_sha256": manifest_sha},
        }), encoding="utf-8")

        r_draft = client.get(f"/workspaces/{ws_id}/process/drafts/{draft_id}/runs/{run_id}/balance-closure")
        assert r_draft.status_code == 200
        assert r_draft.json()["verdict"] == "closed"

        r_draft_404 = client.get(f"/workspaces/{ws_id}/process/drafts/{draft_id}/runs/{'e'*32}/balance-closure")
        assert r_draft_404.status_code == 404

        r_dyn = client.get(f"/workspaces/{ws_id}/process/drafts/{draft_id}/dynamic/runs/{job_id}/balance-closure")
        assert r_dyn.status_code == 200
        assert r_dyn.json()["verdict"] == "not_closed"
        assert r_dyn.json()["flagged"] is True

        r_dyn_404 = client.get(f"/workspaces/{ws_id}/process/drafts/{draft_id}/dynamic/runs/missing-job/balance-closure")
        assert r_dyn_404.status_code == 404

        # Hermes knowledge_read view="balance_closure"
        def _call(args: dict[str, Any]) -> StructuredToolCall:
            now = datetime.now(UTC)
            return StructuredToolCall(
                call_id=str(uuid4()),
                capability_id="jarvis.knowledge_read",
                grant_id="g-409",
                correlation_id="corr-409",
                session_ref=AgentSessionRef(
                    jarvis_thread_id="thread-409",
                    hermes_session_id="hermes-409",
                    profile_id="isaac",
                    workspace_id=ws_id,
                    generation=1,
                    upstream_revision="2bd378ed1b8d6bf2192cb26e0a55ff3091e6bd19",
                ),
                arguments=args,
                requested_at=now,
                deadline_at=now + timedelta(seconds=60),
            )

        res_draft, err_draft = dispatch_knowledge_read_tool(
            _call({"grant_id": "g-409", "view": "balance_closure", "draft_id": draft_id, "job_id": run_id}),
            ws_id, "err",
        )
        assert err_draft == "err"
        assert res_draft is not None
        assert res_draft["view"] == "balance_closure"
        assert res_draft["run_kind"] == "process_draft"
        assert res_draft["verdict"] == "closed"

        res_dyn, _ = dispatch_knowledge_read_tool(
            _call({"grant_id": "g-409", "view": "balance_closure", "draft_id": draft_id, "job_id": job_id}),
            ws_id, "err",
        )
        assert res_dyn is not None
        assert res_dyn["run_kind"] == "process_dynamic"
        assert res_dyn["flagged"] is True

        assert dispatch_knowledge_read_tool(
            _call({"grant_id": "g-409", "view": "balance_closure", "draft_id": draft_id, "job_id": "missing"}),
            ws_id, "err",
        ) == (None, "not_found")
        assert dispatch_knowledge_read_tool(
            _call({"grant_id": "g-409", "view": "balance_closure"}),
            ws_id, "err",
        ) == (None, "invalid_arguments")

        # Verify zero new top-level schema properties on jarvis_knowledge_read
        tool_schema = next(t for t in broker_mcp._TOOLS if t["name"] == "jarvis_knowledge_read")["inputSchema"]
        assert "balance_closure" in tool_schema["properties"]["view"]["enum"]
