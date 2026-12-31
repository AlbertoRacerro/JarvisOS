from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.core.schema import CURRENT_SCHEMA_MIGRATION_ID
from app.main import app
from app.modules.ai.retrieval_owners import canonical_owner_documents
from app.modules.ai.simulated_conversations import (
    SimulatedConversationConflictError,
    SimulatedConversationFeedbackCreate,
    SimulatedConversationImport,
    add_simulated_conversation_feedback,
    import_simulated_conversation,
)
from app.modules.memory.living_memory import search_past_chats


def _create_workspace(client: TestClient, name: str = "Sim Viewer WS") -> str:
    slug = name.lower().replace(" ", "-")
    resp = client.post(
        "/workspaces",
        json={"name": name, "slug": slug, "description": "Isolated simulation viewer test workspace"},
    )
    assert resp.status_code in (200, 201), resp.text
    return str(resp.json()["id"])


def _base_payload(workspace_id: str | None, external_id: str | None = "sim-run-001") -> dict[str, Any]:
    return {
        "external_id": external_id,
        "workspace_id": workspace_id,
        "title": "Public Thermal Check Simulation",
        "subject": "heat transfer sanity check",
        "branch_ref": "main",
        "model_id": "local-test-model",
        "simulator_model": "supervisor-sim-v1",
        "status": "completed",
        "metadata": {"source": "unit-test", "tag": "alpha"},
        "turns": [
            {
                "turn_index": 0,
                "speaker": "supervisor_sim",
                "content": "Estimate steady-state delta T for UNIQUE_SIM_TOKEN_9876.",
            },
            {
                "turn_index": 1,
                "speaker": "assistant",
                "content": "With Q = 10 W and R = 2 K/W, delta T = 20 K (UNIQUE_SIM_TOKEN_9876).",
                "elapsed_ms": 1450,
                "input_tokens": 120,
                "output_tokens": 48,
                "tokens_per_second": 33.1,
                "tools_used": ["calc_delta_t", {"name": "unit_check", "args": {"unit": "K", "value": 20}}],
                "raw_usage": {"prompt_tokens": 120, "completion_tokens": 48, "extra": {"cached": False}},
            },
        ],
    }


def _table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    tables = (
        "ai_threads",
        "ai_thread_interactions",
        "decisions",
        "events",
        "ai_jobs",
        "context_records_fts",
    )
    return {table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]) for table in tables}


def test_migration_0053_fresh_and_upgrade_path(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    assert CURRENT_SCHEMA_MIGRATION_ID == "0053_simulated_conversations"

    with open_sqlite_connection() as conn:
        for table in (
            "simulated_conversations",
            "simulated_conversation_turns",
            "simulated_conversation_feedback",
        ):
            assert (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (table,),
                ).fetchone()
                is not None
            )
        assert (
            conn.execute(
                "SELECT 1 FROM schema_migrations WHERE migration_id = '0053_simulated_conversations'"
            ).fetchone()
            is not None
        )

        # Simulate a pre-0053 database by dropping the three tables and the migration record.
        conn.execute("DROP TABLE simulated_conversation_feedback")
        conn.execute("DROP TABLE simulated_conversation_turns")
        conn.execute("DROP TABLE simulated_conversations")
        conn.execute("DELETE FROM schema_migrations WHERE migration_id = '0053_simulated_conversations'")
        conn.commit()

    initialize_database()

    with open_sqlite_connection(read_only=True) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'simulated_conversation%'"
            ).fetchall()
        }
        assert tables == {
            "simulated_conversations",
            "simulated_conversation_turns",
            "simulated_conversation_feedback",
        }
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name LIKE 'idx_simulated_conversation%'"
            ).fetchall()
        }
        assert {
            "idx_simulated_conversations_workspace_updated",
            "idx_simulated_conversation_turns_conv_idx",
            "idx_simulated_conversation_feedback_conv_created",
            "idx_simulated_conversation_feedback_turn_id",
        }.issubset(indexes)
        assert (
            conn.execute(
                "SELECT 1 FROM schema_migrations WHERE migration_id = '0053_simulated_conversations'"
            ).fetchone()
            is not None
        )


def test_simulated_conversations_crud_immutable_retry_feedback_and_isolation(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()

    with TestClient(app) as client:
        ws_a = _create_workspace(client, "Workspace A")
        ws_b = _create_workspace(client, "Workspace B")

        # Seed real records in ordinary owners before capturing baseline counts for strict isolation.
        real_thread = client.post("/ai/threads", json={"workspace_id": ws_a, "title": "Ordinary user thread"})
        assert real_thread.status_code == 200, real_thread.text
        real_thread_id = real_thread.json()["id"]

        with open_sqlite_connection() as conn:
            conn.execute(
                """
                INSERT INTO ai_flows (
                    id, workspace_id, task_kind, state, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    "flow_real_1",
                    ws_a,
                    "thread_turn",
                    "complete",
                    "2026-12-31T12:00:00Z",
                    "2026-12-31T12:00:00Z",
                ),
            )
            conn.execute(
                """
                INSERT INTO ai_thread_interactions (
                    id, thread_id, request_id, request_digest, interaction_index,
                    user_text, assistant_text, flow_id, persistence_state,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "int_real_1",
                    real_thread_id,
                    "req_real_1",
                    "digest_real_1",
                    0,
                    "Ordinary question",
                    "Ordinary answer",
                    "flow_real_1",
                    "captured",
                    "2026-12-31T12:00:00Z",
                    "2026-12-31T12:00:00Z",
                ),
            )
            conn.execute(
                """
                INSERT INTO decisions (
                    id, workspace_id, title, decision_text, rationale, status,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "dec_real_1",
                    ws_a,
                    "Ordinary engineering decision",
                    "Keep test wall thickness above baseline.",
                    "Baseline structural margin.",
                    "accepted",
                    "2026-12-31T12:00:00Z",
                    "2026-12-31T12:00:00Z",
                ),
            )
            conn.commit()
            counts_before = _table_counts(conn)

        payload = _base_payload(ws_a, "sim-run-001")
        created = client.post("/ai/simulated-conversations", json=payload)
        assert created.status_code == 200, created.text
        created_body = created.json()
        conv_id = created_body["id"]
        turn_ids_by_index = {t["turn_index"]: t["id"] for t in created_body["turns"]}
        assert created_body["external_id"] == "sim-run-001"
        assert created_body["turn_count"] == 2
        assert created_body["feedback_count"] == 0
        assert created_body["turns"][0]["speaker"] == "supervisor_sim"
        assert created_body["turns"][1]["speaker"] == "assistant"
        assert created_body["turns"][1]["elapsed_ms"] == 1450
        assert created_body["turns"][1]["input_tokens"] == 120
        assert created_body["turns"][1]["output_tokens"] == 48
        assert created_body["turns"][1]["tokens_per_second"] == 33.1
        assert created_body["turns"][1]["tools_used"] == [
            "calc_delta_t",
            {"name": "unit_check", "args": {"unit": "K", "value": 20}},
        ]
        assert created_body["turns"][1]["raw_usage"] == {
            "completion_tokens": 48,
            "extra": {"cached": False},
            "prompt_tokens": 120,
        }

        # Changing snapshot BEFORE any feedback exists must fail with 409 (immutable contract).
        changed_before_review = client.post(
            "/ai/simulated-conversations",
            json={**payload, "title": "Changed Title Before Review"},
        )
        assert changed_before_review.status_code == 409, changed_before_review.text

        # Global conversation (workspace_id is NULL) should appear in every workspace query.
        global_conv = client.post(
            "/ai/simulated-conversations",
            json={
                "external_id": "sim-run-global",
                "workspace_id": None,
                "title": "Global Simulation",
                "turns": [{"speaker": "supervisor_sim", "content": "Hello globally"}],
            },
        )
        assert global_conv.status_code == 200, global_conv.text
        global_id = global_conv.json()["id"]

        # Without external_id, each call creates a distinct record.
        anon_1 = client.post(
            "/ai/simulated-conversations",
            json=_base_payload(ws_a, external_id=None),
        )
        anon_2 = client.post(
            "/ai/simulated-conversations",
            json=_base_payload(ws_a, external_id=None),
        )
        assert anon_1.status_code == 200 and anon_2.status_code == 200
        assert anon_1.json()["id"] != anon_2.json()["id"]

        # Append feedback on assistant turn, supervisor_sim turn, and overall conversation.
        fb_assistant = client.post(
            f"/ai/simulated-conversations/{conv_id}/feedback",
            params={"workspace_id": ws_a},
            json={"turn_index": 1, "verdict": "good", "note": "Clear calculation and units."},
        )
        assert fb_assistant.status_code == 200, fb_assistant.text
        assert fb_assistant.json()["turn_index"] == 1
        assert fb_assistant.json()["turn_id"] == turn_ids_by_index[1]
        assert fb_assistant.json()["author"] == "maintainer"

        fb_sim = client.post(
            f"/ai/simulated-conversations/{conv_id}/feedback",
            params={"workspace_id": ws_a},
            json={"turn_index": 0, "verdict": "note", "note": "Prompt was unambiguous."},
        )
        assert fb_sim.status_code == 200, fb_sim.text
        assert fb_sim.json()["turn_index"] == 0
        assert fb_sim.json()["turn_id"] == turn_ids_by_index[0]

        fb_overall = client.post(
            f"/ai/simulated-conversations/{conv_id}/feedback",
            params={"workspace_id": ws_a},
            json={"turn_index": None, "verdict": "accept", "note": "Overall solid simulation."},
        )
        assert fb_overall.status_code == 200, fb_overall.text
        assert fb_overall.json()["turn_index"] is None
        assert fb_overall.json()["turn_id"] is None

        # Identical retry (with reordered dict keys and reordered turn list keeping explicit turn_index)
        # returns the exact stored snapshot without replacing rows or losing feedback bindings.
        equivalent_retry_payload = {
            **payload,
            "metadata": {"tag": "alpha", "source": "unit-test"},
            "turns": [
                {
                    **payload["turns"][1],
                    "tools_used": [
                        "calc_delta_t",
                        {"args": {"value": 20, "unit": "K"}, "name": "unit_check"},
                    ],
                    "raw_usage": {
                        "extra": {"cached": False},
                        "prompt_tokens": 120,
                        "completion_tokens": 48,
                    },
                },
                payload["turns"][0],
            ],
        }
        reimported = client.post("/ai/simulated-conversations", json=equivalent_retry_payload)
        assert reimported.status_code == 200, reimported.text
        reimported_body = reimported.json()
        assert reimported_body["id"] == conv_id
        assert reimported_body["created_at"] == created_body["created_at"]
        assert reimported_body["updated_at"] == created_body["updated_at"]
        assert {t["turn_index"]: t["id"] for t in reimported_body["turns"]} == turn_ids_by_index
        assert reimported_body["feedback_count"] == 3
        assert len(reimported_body["feedback"]) == 3

        # Workspace filtering on list
        list_a = client.get("/ai/simulated-conversations", params={"workspace_id": ws_a})
        assert list_a.status_code == 200
        ids_a = {item["id"] for item in list_a.json()}
        assert {conv_id, global_id}.issubset(ids_a)

        list_b = client.get("/ai/simulated-conversations", params={"workspace_id": ws_b})
        assert list_b.status_code == 200
        ids_b = {item["id"] for item in list_b.json()}
        assert conv_id not in ids_b
        assert global_id in ids_b

        list_all = client.get("/ai/simulated-conversations")
        assert list_all.status_code == 200
        assert {conv_id, global_id}.issubset({item["id"] for item in list_all.json()})

        # Optional workspace_id query on detail and feedback endpoints
        assert client.get(f"/ai/simulated-conversations/{conv_id}").status_code == 200
        assert client.get(f"/ai/simulated-conversations/{conv_id}", params={"workspace_id": ws_a}).status_code == 200
        assert client.get(f"/ai/simulated-conversations/{conv_id}", params={"workspace_id": ws_b}).status_code == 404
        assert client.get(f"/ai/simulated-conversations/{conv_id}/feedback").status_code == 200
        assert (
            client.get(f"/ai/simulated-conversations/{conv_id}/feedback", params={"workspace_id": ws_a}).status_code
            == 200
        )
        assert (
            client.get(f"/ai/simulated-conversations/{conv_id}/feedback", params={"workspace_id": ws_b}).status_code
            == 404
        )
        assert (
            client.post(
                f"/ai/simulated-conversations/{conv_id}/feedback",
                params={"workspace_id": ws_b},
                json={"note": "cross-workspace rejected"},
            ).status_code
            == 404
        )

        # Global record remains visible and writable under any workspace_id query.
        assert client.get(f"/ai/simulated-conversations/{global_id}", params={"workspace_id": ws_b}).status_code == 200
        assert (
            client.get(f"/ai/simulated-conversations/{global_id}/feedback", params={"workspace_id": ws_b}).status_code
            == 200
        )
        global_fb = client.post(
            f"/ai/simulated-conversations/{global_id}/feedback",
            params={"workspace_id": ws_b},
            json={"turn_index": 0, "note": "Reviewed from workspace B view."},
        )
        assert global_fb.status_code == 200, global_fb.text

        # Strict isolation checks: no ordinary/truth/event/job/FTS table changed.
        with open_sqlite_connection(read_only=True) as conn:
            counts_after = _table_counts(conn)
        assert counts_after == counts_before

        # search_past_chats matches ordinary record but never simulated markers.
        assert search_past_chats("Ordinary question", workspace_id=ws_a)
        assert search_past_chats("UNIQUE_SIM_TOKEN_9876", workspace_id=ws_a) == []
        assert search_past_chats("UNIQUE_SIM_TOKEN_9876", workspace_id=ws_b) == []

        # canonical_owner_documents emits ordinary owners (ai_threads and modeling) with zero simulated markers.
        owner_docs = list(canonical_owner_documents())
        owners = {doc.source_ref.authority_owner for doc in owner_docs}
        assert "ai_threads" in owners
        assert "modeling" in owners
        assert "simulated_conversations" not in owners
        assert all("UNIQUE_SIM_TOKEN_9876" not in doc.text for doc in owner_docs)


def test_conflicting_reimports_and_db_foreign_keys(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()

    with TestClient(app) as client:
        ws_a = _create_workspace(client, "Workspace A")
        ws_b = _create_workspace(client, "Workspace B")

        payload = _base_payload(ws_a, "sim-immutable-001")
        created = client.post("/ai/simulated-conversations", json=payload)
        assert created.status_code == 200
        created_body = created.json()
        conv_id = created_body["id"]
        orig_turn_ids = [t["id"] for t in created_body["turns"]]

        fb = client.post(
            f"/ai/simulated-conversations/{conv_id}/feedback",
            json={"turn_index": 1, "verdict": "good", "note": "Anchored to exact turn."},
        )
        assert fb.status_code == 200
        orig_fb_id = fb.json()["id"]
        orig_fb_turn_id = fb.json()["turn_id"]

        conflicting_variants = [
            ("title", {**payload, "title": "Renamed Simulation"}),
            ("subject", {**payload, "subject": "different subject"}),
            ("branch_ref", {**payload, "branch_ref": "other-branch"}),
            ("model_id", {**payload, "model_id": "other-model"}),
            ("simulator_model", {**payload, "simulator_model": "other-sim"}),
            ("status", {**payload, "status": "failed"}),
            ("metadata", {**payload, "metadata": {"source": "unit-test", "tag": "beta"}}),
            ("created_at", {**payload, "created_at": "2020-01-01T00:00:00Z"}),
            ("updated_at", {**payload, "updated_at": "2020-01-01T00:00:00Z"}),
            ("workspace_change", {**payload, "workspace_id": ws_b}),
            ("workspace_to_global", {**payload, "workspace_id": None}),
            ("shorter_turns", {**payload, "turns": [payload["turns"][0]]}),
            (
                "front_inserted_shift",
                {
                    **payload,
                    "turns": [
                        {"speaker": "supervisor_sim", "content": "Inserted at front"},
                        {"speaker": "supervisor_sim", "content": payload["turns"][0]["content"]},
                        {"speaker": "assistant", "content": payload["turns"][1]["content"]},
                    ],
                },
            ),
            (
                "changed_speaker",
                {
                    **payload,
                    "turns": [
                        payload["turns"][0],
                        {**payload["turns"][1], "speaker": "supervisor_sim"},
                    ],
                },
            ),
            (
                "changed_content",
                {
                    **payload,
                    "turns": [
                        payload["turns"][0],
                        {**payload["turns"][1], "content": "Mutated answer content."},
                    ],
                },
            ),
            (
                "changed_metric",
                {
                    **payload,
                    "turns": [
                        payload["turns"][0],
                        {**payload["turns"][1], "elapsed_ms": 9999},
                    ],
                },
            ),
            (
                "changed_raw_usage_none_vs_empty",
                {
                    **payload,
                    "turns": [
                        {**payload["turns"][0], "raw_usage": {}},
                        payload["turns"][1],
                    ],
                },
            ),
            (
                "changed_turn_created_at",
                {
                    **payload,
                    "turns": [
                        payload["turns"][0],
                        {**payload["turns"][1], "created_at": "2020-01-01T00:00:00Z"},
                    ],
                },
            ),
        ]

        for label, variant in conflicting_variants:
            resp = client.post("/ai/simulated-conversations", json=variant)
            assert resp.status_code == 409, f"{label}: expected 409, got {resp.status_code} ({resp.text})"

        # Stored snapshot and feedback binding remain completely untouched.
        detail = client.get(f"/ai/simulated-conversations/{conv_id}")
        assert detail.status_code == 200
        detail_body = detail.json()
        assert detail_body["title"] == payload["title"]
        assert detail_body["workspace_id"] == ws_a
        assert [t["id"] for t in detail_body["turns"]] == orig_turn_ids
        assert len(detail_body["feedback"]) == 1
        assert detail_body["feedback"][0]["id"] == orig_fb_id
        assert detail_body["feedback"][0]["turn_id"] == orig_fb_turn_id

        # Database-level FK guarantees: deleting a turn with feedback fails, and unknown workspace_id fails.
        with open_sqlite_connection() as conn:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM simulated_conversation_turns WHERE id = ?", (orig_fb_turn_id,))
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO simulated_conversations (
                        id, external_id, workspace_id, title, status, metadata_json, created_at, updated_at
                    ) VALUES ('c_bad', NULL, 'no_such_ws', 'Bad', 'completed', '{}', 't', 't')
                    """
                )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO simulated_conversation_feedback (
                        id, conversation_id, turn_id, turn_index, author, verdict, note, created_at
                    ) VALUES ('fb_bad', ?, NULL, 1, 'maintainer', NULL, 'orphan', 't')
                    """,
                    (conv_id,),
                )
            conn.rollback()


def test_validation_metrics_and_errors(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()

    with TestClient(app) as client:
        ws_a = _create_workspace(client, "Workspace A")

        # 404 on unknown conversation id
        assert client.get("/ai/simulated-conversations/does-not-exist").status_code == 404
        assert client.get("/ai/simulated-conversations/does-not-exist/feedback").status_code == 404
        assert (
            client.post("/ai/simulated-conversations/does-not-exist/feedback", json={"note": "missing"}).status_code
            == 404
        )

        # Import validation errors
        invalid_imports: list[dict[str, Any]] = [
            {**_base_payload(ws_a, "bad-title"), "title": "   "},
            {**_base_payload(ws_a, "bad-status"), "status": "   "},
            {**_base_payload(ws_a, "   ")},
            {**_base_payload("   ", "bad-ws-blank")},
            {**_base_payload("nonexistent-ws", "bad-ws-missing")},
            {
                **_base_payload(ws_a, "bad-turn-neg"),
                "turns": [{"turn_index": -1, "speaker": "assistant", "content": "neg"}],
            },
            {
                **_base_payload(ws_a, "bad-turn-dup"),
                "turns": [
                    {"turn_index": 0, "speaker": "supervisor_sim", "content": "a"},
                    {"turn_index": 0, "speaker": "assistant", "content": "b"},
                ],
            },
            {
                **_base_payload(ws_a, "bad-speaker"),
                "turns": [{"speaker": "user", "content": "wrong speaker"}],
            },
            {
                **_base_payload(ws_a, "bad-elapsed-neg"),
                "turns": [{"speaker": "assistant", "content": "x", "elapsed_ms": -1}],
            },
            {
                **_base_payload(ws_a, "bad-input-neg"),
                "turns": [{"speaker": "assistant", "content": "x", "input_tokens": -5}],
            },
            {
                **_base_payload(ws_a, "bad-output-neg"),
                "turns": [{"speaker": "assistant", "content": "x", "output_tokens": -2}],
            },
            {
                **_base_payload(ws_a, "bad-tps-neg"),
                "turns": [{"speaker": "assistant", "content": "x", "tokens_per_second": -0.1}],
            },
            {
                **_base_payload(ws_a, "bad-bool-metric"),
                "turns": [{"speaker": "assistant", "content": "x", "input_tokens": True}],
            },
        ]
        for bad in invalid_imports:
            resp = client.post("/ai/simulated-conversations", json=bad)
            assert resp.status_code == 422, f"{bad.get('external_id')}: expected 422, got {resp.status_code} ({resp.text})"

        # Non-finite JSON floats (NaN / Infinity / -Infinity) rejected with 422
        for raw_num in ("NaN", "Infinity", "-Infinity"):
            raw_body = (
                f'{{"external_id":"bad-nonfinite-{raw_num}","workspace_id":{json.dumps(ws_a)},'
                f'"title":"Bad Float","turns":[{{"speaker":"assistant","content":"x","tokens_per_second":{raw_num}}}]}}'
            )
            resp = client.post(
                "/ai/simulated-conversations",
                content=raw_body,
                headers={"Content-Type": "application/json"},
            )
            assert resp.status_code == 422, f"{raw_num}: expected 422, got {resp.status_code}"

        raw_usage_nan = (
            f'{{"external_id":"bad-raw-usage-nan","workspace_id":{json.dumps(ws_a)},'
            '"title":"Bad Raw Usage","turns":[{"speaker":"assistant","content":"x","raw_usage":{"loss":NaN}}]}'
        )
        assert (
            client.post(
                "/ai/simulated-conversations",
                content=raw_usage_nan,
                headers={"Content-Type": "application/json"},
            ).status_code
            == 422
        )

        # Zero metrics are accepted and distinct from None
        zero_resp = client.post(
            "/ai/simulated-conversations",
            json={
                "external_id": "zero-metrics",
                "workspace_id": ws_a,
                "title": "Zero Metrics",
                "turns": [
                    {
                        "speaker": "assistant",
                        "content": "instant",
                        "elapsed_ms": 0,
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "tokens_per_second": 0.0,
                    }
                ],
            },
        )
        assert zero_resp.status_code == 200, zero_resp.text
        turn0 = zero_resp.json()["turns"][0]
        assert turn0["elapsed_ms"] == 0
        assert turn0["input_tokens"] == 0
        assert turn0["output_tokens"] == 0
        assert turn0["tokens_per_second"] == 0.0
        conv_id = zero_resp.json()["id"]

        # Blank workspace_id query parameter rejected with 422
        assert client.get("/ai/simulated-conversations", params={"workspace_id": "   "}).status_code == 422
        assert client.get(f"/ai/simulated-conversations/{conv_id}", params={"workspace_id": "   "}).status_code == 422
        assert (
            client.get(f"/ai/simulated-conversations/{conv_id}/feedback", params={"workspace_id": "   "}).status_code
            == 422
        )
        assert (
            client.post(
                f"/ai/simulated-conversations/{conv_id}/feedback",
                params={"workspace_id": "   "},
                json={"note": "blank ws"},
            ).status_code
            == 422
        )

        # Feedback validation
        assert (
            client.post(f"/ai/simulated-conversations/{conv_id}/feedback", json={"note": "   "}).status_code == 422
        )
        assert (
            client.post(
                f"/ai/simulated-conversations/{conv_id}/feedback",
                json={"turn_index": -1, "note": "negative"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/ai/simulated-conversations/{conv_id}/feedback",
                json={"turn_index": True, "note": "bool"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/ai/simulated-conversations/{conv_id}/feedback",
                json={"turn_index": 999, "note": "missing turn"},
            ).status_code
            == 422
        )


def test_concurrent_imports_feedback_and_stale_view(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()

    with TestClient(app) as client:
        ws_a = _create_workspace(client, "Workspace A")
        ws_b = _create_workspace(client, "Workspace B")

    # 1. Concurrent identical imports must all return the exact same stored snapshot.
    same_payload = SimulatedConversationImport(**_base_payload(ws_a, "concurrent-same"))
    barrier_1 = Barrier(6)

    def _run_same(_: int):
        barrier_1.wait()
        return import_simulated_conversation(same_payload)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_run_same, range(6)))

    ids = {r.id for r in results}
    turn_id_tuples = {tuple(t.id for t in r.turns) for r in results}
    assert len(ids) == 1
    assert len(turn_id_tuples) == 1
    conv_id = results[0].id
    expected_turn_1_id = results[0].turns[1].id

    # 2. Concurrent conflicting imports: exactly one succeeds, all others raise SimulatedConversationConflictError.
    barrier_2 = Barrier(4)
    conflict_payloads = [
        SimulatedConversationImport(**{**_base_payload(ws_a, "concurrent-conflict"), "title": f"Variant {i}"})
        for i in range(3)
    ] + [
        SimulatedConversationImport(**{**_base_payload(ws_b, "concurrent-conflict"), "title": "Variant WS-B"})
    ]

    def _run_conflict(payload: SimulatedConversationImport):
        barrier_2.wait()
        try:
            return ("ok", import_simulated_conversation(payload))
        except SimulatedConversationConflictError:
            return ("conflict", None)

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(_run_conflict, conflict_payloads))

    assert [status for status, _ in outcomes].count("ok") == 1
    assert [status for status, _ in outcomes].count("conflict") == 3

    # 3. Concurrent feedback writes + concurrent idempotent retry + stale-view annotation.
    barrier_3 = Barrier(8)

    def _run_mixed(idx: int):
        barrier_3.wait()
        if idx == 0:
            # Stale conflicting re-import attempt fails with conflict without touching the snapshot.
            try:
                import_simulated_conversation(
                    SimulatedConversationImport(**{**_base_payload(ws_a, "concurrent-same"), "title": "Stale Edit"})
                )
            except SimulatedConversationConflictError:
                return "conflict"
            raise AssertionError("Expected conflict on changed snapshot")
        if idx == 1:
            detail = import_simulated_conversation(same_payload)
            assert detail.id == conv_id
            return "retry-ok"
        turn_index = 1 if idx % 2 == 0 else None
        fb = add_simulated_conversation_feedback(
            conv_id,
            SimulatedConversationFeedbackCreate(turn_index=turn_index, note=f"Concurrent note {idx}"),
            workspace_id=ws_a,
        )
        if turn_index == 1:
            assert fb.turn_id == expected_turn_1_id
        else:
            assert fb.turn_id is None
        return "fb-ok"

    with ThreadPoolExecutor(max_workers=8) as pool:
        mixed_outcomes = list(pool.map(_run_mixed, range(8)))

    assert mixed_outcomes.count("conflict") == 1
    assert mixed_outcomes.count("retry-ok") == 1
    assert mixed_outcomes.count("fb-ok") == 6

    with open_sqlite_connection(read_only=True) as conn:
        fb_rows = conn.execute(
            "SELECT turn_id, turn_index, note FROM simulated_conversation_feedback WHERE conversation_id = ?",
            (conv_id,),
        ).fetchall()
    assert len(fb_rows) == 6
    assert {r["note"] for r in fb_rows} == {f"Concurrent note {i}" for i in range(2, 8)}
    for r in fb_rows:
        if r["turn_index"] == 1:
            assert r["turn_id"] == expected_turn_1_id
        else:
            assert r["turn_id"] is None
