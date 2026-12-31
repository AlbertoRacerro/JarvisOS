from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.main import app
from app.modules.ai.retrieval_owners import canonical_owner_documents
from app.modules.memory.living_memory import search_past_chats


def _create_workspace(client: TestClient, name: str = "Sim Viewer WS") -> str:
    slug = name.lower().replace(" ", "-")
    resp = client.post(
        "/workspaces",
        json={"name": name, "slug": slug, "description": "Isolated simulation viewer test workspace"},
    )
    assert resp.status_code in (200, 201), resp.text
    return str(resp.json()["id"])


def test_simulated_conversations_crud_idempotent_import_feedback_and_isolation(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()

    with TestClient(app) as client:
        ws_a = _create_workspace(client, "Workspace A")
        ws_b = _create_workspace(client, "Workspace B")

        payload = {
            "external_id": "sim-run-001",
            "workspace_id": ws_a,
            "title": "Public Thermal Check Simulation",
            "subject": "heat transfer sanity check",
            "branch_ref": "main",
            "model_id": "local-test-model",
            "simulator_model": "supervisor-sim-v1",
            "status": "completed",
            "metadata": {"source": "unit-test"},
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
                    "tools_used": ["calc_delta_t"],
                    "raw_usage": {"prompt_tokens": 120, "completion_tokens": 48},
                },
            ],
        }

        created = client.post("/ai/simulated-conversations", json=payload)
        assert created.status_code == 200, created.text
        created_body = created.json()
        conv_id = created_body["id"]
        assert created_body["external_id"] == "sim-run-001"
        assert created_body["turn_count"] == 2
        assert created_body["feedback_count"] == 0
        assert len(created_body["turns"]) == 2
        assert created_body["turns"][0]["speaker"] == "supervisor_sim"
        assert created_body["turns"][1]["speaker"] == "assistant"
        assert created_body["turns"][1]["elapsed_ms"] == 1450
        assert created_body["turns"][1]["input_tokens"] == 120
        assert created_body["turns"][1]["output_tokens"] == 48
        assert created_body["turns"][1]["tokens_per_second"] == 33.1
        assert created_body["turns"][1]["tools_used"] == ["calc_delta_t"]
        assert created_body["turns"][1]["raw_usage"] == {"completion_tokens": 48, "prompt_tokens": 120}

        # Global conversation (workspace_id is NULL) should appear in every workspace query
        global_conv = client.post(
            "/ai/simulated-conversations",
            json={
                "external_id": "sim-run-global",
                "workspace_id": None,
                "title": "Global Simulation",
                "turns": [{"speaker": "supervisor_sim", "content": "Hello"}],
            },
        )
        assert global_conv.status_code == 200, global_conv.text
        global_id = global_conv.json()["id"]

        # Append per-turn feedback and overall feedback
        fb_turn = client.post(
            f"/ai/simulated-conversations/{conv_id}/feedback",
            json={"turn_index": 1, "verdict": "good", "note": "Clear calculation and units."},
        )
        assert fb_turn.status_code == 200, fb_turn.text
        assert fb_turn.json()["turn_index"] == 1
        assert fb_turn.json()["author"] == "maintainer"

        fb_overall = client.post(
            f"/ai/simulated-conversations/{conv_id}/feedback",
            json={"turn_index": None, "verdict": "accept", "note": "Overall solid simulation."},
        )
        assert fb_overall.status_code == 200, fb_overall.text
        assert fb_overall.json()["turn_index"] is None

        # Feedback list round-trip
        fb_list = client.get(f"/ai/simulated-conversations/{conv_id}/feedback")
        assert fb_list.status_code == 200, fb_list.text
        assert len(fb_list.json()) == 2
        assert fb_list.json()[0]["note"] == "Clear calculation and units."
        assert fb_list.json()[1]["note"] == "Overall solid simulation."

        # Idempotent re-import by external_id keeps the same id and preserves feedback
        updated_payload = {
            **payload,
            "title": "Public Thermal Check Simulation (Updated)",
        }
        reimported = client.post("/ai/simulated-conversations", json=updated_payload)
        assert reimported.status_code == 200, reimported.text
        reimported_body = reimported.json()
        assert reimported_body["id"] == conv_id
        assert reimported_body["title"] == "Public Thermal Check Simulation (Updated)"
        assert reimported_body["feedback_count"] == 2
        assert len(reimported_body["feedback"]) == 2
        assert len(reimported_body["turns"]) == 2

        # Workspace filtering: ws_a gets ws_a + global; ws_b gets only global; omitted gets all
        list_a = client.get("/ai/simulated-conversations", params={"workspace_id": ws_a})
        assert list_a.status_code == 200
        ids_a = [item["id"] for item in list_a.json()]
        assert conv_id in ids_a
        assert global_id in ids_a

        list_b = client.get("/ai/simulated-conversations", params={"workspace_id": ws_b})
        assert list_b.status_code == 200
        ids_b = [item["id"] for item in list_b.json()]
        assert conv_id not in ids_b
        assert global_id in ids_b

        list_all = client.get("/ai/simulated-conversations")
        assert list_all.status_code == 200
        assert {conv_id, global_id}.issubset({item["id"] for item in list_all.json()})

        # Detail endpoint includes ordered turns and feedback
        detail = client.get(f"/ai/simulated-conversations/{conv_id}")
        assert detail.status_code == 200
        assert [t["turn_index"] for t in detail.json()["turns"]] == [0, 1]
        assert len(detail.json()["feedback"]) == 2

        # 404 on unknown conversation id
        assert client.get("/ai/simulated-conversations/does-not-exist").status_code == 404
        assert client.get("/ai/simulated-conversations/does-not-exist/feedback").status_code == 404
        assert (
            client.post(
                "/ai/simulated-conversations/does-not-exist/feedback",
                json={"note": "missing"},
            ).status_code
            == 404
        )

        # Validation: empty feedback note and out-of-range turn_index rejected
        assert (
            client.post(
                f"/ai/simulated-conversations/{conv_id}/feedback",
                json={"note": "   "},
            ).status_code
            == 422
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
                json={"turn_index": 999, "note": "missing turn"},
            ).status_code
            == 422
        )

        # Strict isolation checks
        with open_sqlite_connection(read_only=True) as conn:
            assert conn.execute("SELECT COUNT(*) FROM ai_threads").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM ai_thread_interactions").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0

        past_chat_matches = search_past_chats("UNIQUE_SIM_TOKEN_9876", workspace_id=ws_a)
        assert past_chat_matches == []

        # Seed one real ordinary thread so canonical_owner_documents() is non-empty and exercises every assertion.
        real_thread = client.post("/ai/threads", json={"workspace_id": ws_a, "title": "Ordinary user thread"})
        assert real_thread.status_code == 200
        owner_docs = list(canonical_owner_documents())
        assert len(owner_docs) >= 1
        assert all("UNIQUE_SIM_TOKEN_9876" not in doc.text for doc in owner_docs)
        assert all(doc.source_ref.authority_owner != "simulated_conversations" for doc in owner_docs)
