"""Offline tests for Spec 412 engineering heuristics library, HTTP route, and Hermes view."""
from __future__ import annotations

import sqlite3

from fastapi.testclient import TestClient

from app.core.consult_schema import CONSULT_SCHEMA_INDEX_STATEMENTS, CONSULT_SCHEMA_STATEMENTS
from app.core.database import initialize_database, open_sqlite_connection
from app.main import create_app
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.consult.heuristics import BUILTIN_HEURISTICS, search_heuristics


def _create_consult_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    for stmt in CONSULT_SCHEMA_STATEMENTS:
        conn.execute(stmt)
    for stmt in CONSULT_SCHEMA_INDEX_STATEMENTS:
        conn.execute(stmt)
    return conn


def _insert_consult(
    conn: sqlite3.Connection,
    *,
    attempt_id: str,
    workspace_id: str,
    state: str = "sent",
    kind: str = "engineering",
    modules_json: str = '["process"]',
    packet_text: str = "How to check mass balance?",
    answer_text: str = "Verify mass balance closure across every unit before interpreting yields.",
    verdicts: tuple[str, ...] = (),
) -> None:
    conn.execute(
        """
        INSERT INTO consult_attempts (
            id, workspace_id, thread_id, turn_id, kind, local_only, packet_text,
            packet_sha256, brief_sha256, modules_json, gate_steps_json, result_code,
            rewrite_count, mode, account_id, model_id, sanitizer_kind, approval,
            audit, state, ai_job_id, created_at, updated_at
        ) VALUES (?, ?, 't1', 'turn1', ?, 0, ?, ?, NULL, ?, '[]', NULL, 0, 'ask',
                  'acct-1', 'model-1', 'model_local', 'operator', 0, ?, NULL,
                  '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')
        """,
        (attempt_id, workspace_id, kind, packet_text, f"sha-{attempt_id}", modules_json, state),
    )
    conn.execute(
        """
        INSERT INTO consult_answers (id, attempt_id, answer_text, answer_sha256, model_id, created_at)
        VALUES (?, ?, ?, ?, 'model-1', '2026-12-01T00:01:00Z')
        """,
        (f"ans-{attempt_id}", attempt_id, answer_text, f"ansha-{attempt_id}"),
    )
    for idx, verdict in enumerate(verdicts):
        conn.execute(
            """
            INSERT INTO consult_feedback (id, attempt_id, verdict, note, trigger_codes_json, created_at)
            VALUES (?, ?, ?, NULL, '[]', ?)
            """,
            (f"cf-{attempt_id}-{idx}", attempt_id, verdict, f"2026-12-01T00:0{2 + idx}:00Z"),
        )


def test_builtin_catalog_completeness() -> None:
    assert len(BUILTIN_HEURISTICS) >= 8
    by_id = {item["id"]: item for item in BUILTIN_HEURISTICS}
    required_ids = {
        "model-choice-over-parameters",
        "active-constraint-first",
        "sensitivity-times-uncertainty",
        "controllable-vs-imposed",
        "dimensionless-regime-before-scale",
        "balance-closure-before-interpretation",
        "coarse-screening-before-field",
        "order-of-magnitude-sanity",
    }
    assert required_ids.issubset(by_id.keys())
    for item in BUILTIN_HEURISTICS:
        assert item["source"] == "builtin"
        assert item["title"]
        assert item["domain"]
        assert len(item["situation_tags"]) >= 3
        assert item["summary"]
        assert 2 <= len(item["checklist"]) <= 4


def test_search_heuristics_matching_domain_and_limit_clamping() -> None:
    conn = _create_consult_db()
    res = search_heuristics(conn, query="reynolds dimensionless scaling", domain="cfd", limit=50)
    assert res["domain"] == "cfd"
    assert res["count"] >= 1
    assert res["items"][0]["id"] == "dimensionless-regime-before-scale"
    assert all(item["domain"] == "cfd" for item in res["items"])

    res_min = search_heuristics(conn, query="", limit=0)
    assert res_min["count"] == 1

    res_empty_db = sqlite3.connect(":memory:")
    res_graceful = search_heuristics(res_empty_db, query="active constraint", limit=5)
    assert res_graceful["count"] >= 1
    assert res_graceful["consult_count"] == 0
    assert res_graceful["items"][0]["id"] == "active-constraint-first"


def test_consult_reuse_verdicts_redaction_and_workspace_scope() -> None:
    conn = _create_consult_db()
    _insert_consult(
        conn,
        attempt_id="c-accepted",
        workspace_id="ws-1",
        packet_text="Turbulence closure mismatch",
        answer_text="Check /home/user/private/run.log and sk-secret1234567890abcd before tuning turbulence.",
        verdicts=("accepted",),
    )
    _insert_consult(
        conn,
        attempt_id="c-unrated",
        workspace_id="ws-1",
        packet_text="Turbulence wall function",
        answer_text="Use y+ checks for turbulence wall functions.",
        verdicts=(),
    )
    _insert_consult(
        conn,
        attempt_id="c-rejected",
        workspace_id="ws-1",
        packet_text="Turbulence rejected advice",
        answer_text="Ignore turbulence convergence.",
        verdicts=("accepted", "rejected"),
    )
    _insert_consult(
        conn,
        attempt_id="c-other-ws",
        workspace_id="ws-2",
        packet_text="Turbulence in ws-2",
        answer_text="Turbulence note from ws-2.",
        verdicts=("accepted",),
    )
    _insert_consult(
        conn,
        attempt_id="c-long",
        workspace_id="ws-1",
        packet_text="Turbulence long answer",
        answer_text="Turbulence " + ("detail " * 80) + r" C:\Users\dev\case\mesh.msh api_key=supersecret99",
        verdicts=("accepted",),
    )

    res = search_heuristics(conn, query="turbulence", workspace_id="ws-1", limit=10)
    consult_items = [item for item in res["items"] if item["source"] == "consult"]
    consult_ids = [item["id"] for item in consult_items]

    assert "consult:c-accepted" in consult_ids
    assert "consult:c-unrated" in consult_ids
    assert "consult:c-rejected" not in consult_ids
    assert "consult:c-other-ws" not in consult_ids

    accepted_idx = consult_ids.index("consult:c-accepted")
    unrated_idx = consult_ids.index("consult:c-unrated")
    assert accepted_idx < unrated_idx

    accepted_item = consult_items[accepted_idx]
    assert "/home/user" not in accepted_item["summary"]
    assert "sk-secret1234567890abcd" not in accepted_item["summary"]
    assert "[REDACTED_PATH]" in accepted_item["summary"]
    assert "[REDACTED_SECRET]" in accepted_item["summary"]

    long_item = next(item for item in consult_items if item["id"] == "consult:c-long")
    assert len(long_item["summary"]) <= 400
    assert r"C:\Users" not in long_item["summary"]


def test_http_route_and_hermes_knowledge_read(isolated_data_root: None) -> None:
    initialize_database()
    app = create_app()
    with TestClient(app) as client:
        with open_sqlite_connection() as conn:
            _insert_consult(
                conn,
                attempt_id="c-http-1",
                workspace_id="ws-alpha",
                modules_json='["process"]',
                packet_text="Flowsheet balance check",
                answer_text="Verify mass balance closure at /tmp/secret/run.out before comparing KPIs.",
                verdicts=("accepted",),
            )
            conn.commit()

        resp = client.get(
            "/ai/consult/heuristics",
            params={"query": "balance closure", "domain": "process", "workspace_id": "ws-alpha", "limit": 5},
        )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["query"] == "balance closure"
    assert payload["domain"] == "process"
    assert payload["workspace_id"] == "ws-alpha"
    assert payload["count"] == len(payload["items"]) >= 2
    assert payload["builtin_count"] >= 1
    assert payload["consult_count"] == 1
    assert "/tmp/secret" not in str(payload)

    call = StructuredToolCall(
        call_id="call-1",
        grant_id="grant-1",
        correlation_id="corr-1",
        requested_at="2026-12-01T00:00:00Z",
        deadline_at="2026-12-01T00:05:00Z",
        capability_id="jarvis.knowledge_read",
        arguments={
            "view": "engineering_heuristics",
            "workspace_id": "ws-alpha",
            "query": "balance closure",
            "limit": 4,
        },
    )
    tool_result, err = dispatch_knowledge_read_tool(call, "ws-alpha", "tool_error")
    assert tool_result is not None, err
    assert tool_result["view"] == "engineering_heuristics"
    assert tool_result["count"] >= 2
    assert "/tmp/secret" not in str(tool_result)
