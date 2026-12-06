"""Offline tests for Spec 440: TEMPORAL-GRAPH-MEMORY-1."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.core.database import initialize_database, open_sqlite_connection
from app.modules.ai.context_builder import canonical_digest
from app.modules.ai.jarvis_context_models import SourceRef
from app.modules.ai.retrieval_contracts import IndexDocument
from app.modules.ai.retrieval_index import SQLiteIndexStore
from app.modules.ai.retrieval_query import query_context
from app.modules.ai.temporal_graph_memory import (
    expand_evidence_with_temporal_graph,
    temporal_graph_memory_enabled,
)


def _seed_workspace_graph(workspace_id: str = "w1") -> None:
    t0 = "2026-01-01T00:00:00+00:00"
    t1 = "2026-01-02T00:00:00+00:00"
    t2 = "2026-01-03T00:00:00+00:00"
    t3 = "2026-01-04T00:00:00+00:00"

    with open_sqlite_connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO workspaces (id, name, slug, description, status, created_at, updated_at) "
            "VALUES (?, 'Test Workspace', 'w1', 'Spec 440 test ws', 'active', ?, ?)",
            (workspace_id, t0, t0),
        )
        # 1-hop upstream of param-1 (fresh, oldest)
        conn.execute(
            "INSERT INTO assumptions (id, workspace_id, statement, scope, confidence, status, origin, created_at, updated_at) "
            "VALUES ('asm-1', ?, 'Steady state feed', 'process', 'high', 'accepted', 'user', ?, ?)",
            (workspace_id, t0, t0),
        )
        # Seed node (marked stale)
        conn.execute(
            "INSERT INTO parameters (id, workspace_id, name, value, unit, value_status, status, origin, source_ref, created_at, updated_at) "
            "VALUES ('param-1', ?, 'Feed Rate', '100', 'kg/h', 'accepted', 'accepted', 'user', 'assumption:asm-1', ?, ?)",
            (workspace_id, t0, t0),
        )
        conn.execute(
            "INSERT INTO parameters (id, workspace_id, name, value, unit, value_status, status, origin, created_at, updated_at) "
            "VALUES ('param-2', ?, 'Feed Rate', '120', 'kg/h', 'accepted', 'accepted', 'user', ?, ?)",
            (workspace_id, t3, t3),
        )
        conn.execute(
            "INSERT INTO model_specs (id, workspace_id, title, engineering_question, created_at, updated_at) "
            "VALUES ('ms-1', ?, 'Reactor Model', 'Yield sizing', ?, ?)",
            (workspace_id, t0, t0),
        )
        conn.execute(
            "INSERT INTO artifacts (id, workspace_id, filename, stored_path, artifact_type, mime_type, sha256, status, created_at) "
            "VALUES ('art-1', ?, 'sim.py', '/mock/sim.py', 'python_script', 'text/x-python', ?, 'registered', ?)",
            (workspace_id, "a" * 64, t0),
        )
        conn.execute(
            "INSERT INTO model_versions (id, workspace_id, model_spec_id, version_label, implementation_artifact_id, implementation_kind, status, created_at) "
            "VALUES ('mv-1', ?, 'ms-1', 'v1.0', 'art-1', 'calc_v0', 'ready', ?)",
            (workspace_id, t0),
        )

        payload = json.dumps({"feed_rate": {"value": 100.0, "unit": "kg/h", "source_parameter_id": "param-1"}})
        # 1-hop downstream fresh (t1)
        conn.execute(
            "INSERT INTO simulation_runs (id, workspace_id, model_version_id, run_label, status, input_payload, output_payload, started_at, completed_at, created_at) "
            "VALUES ('run-1', ?, 'mv-1', 'Run 1', 'succeeded', ?, '{}', ?, ?, ?)",
            (workspace_id, payload, t1, t1, t1),
        )
        # 1-hop downstream fresh (t2 - newer)
        conn.execute(
            "INSERT INTO simulation_runs (id, workspace_id, model_version_id, run_label, status, input_payload, output_payload, started_at, completed_at, created_at) "
            "VALUES ('run-2', ?, 'mv-1', 'Run 2', 'succeeded', ?, '{}', ?, ?, ?)",
            (workspace_id, payload, t2, t2, t2),
        )
        # 1-hop downstream stale (t3 - newest timestamp, but stale)
        conn.execute(
            "INSERT INTO simulation_runs (id, workspace_id, model_version_id, run_label, status, input_payload, output_payload, started_at, completed_at, created_at) "
            "VALUES ('run-stale', ?, 'mv-1', 'Run Stale', 'succeeded', ?, '{}', ?, ?, ?)",
            (workspace_id, payload, t3, t3, t3),
        )
        # 2-hop downstream (must not appear in 1-hop expansion)
        conn.execute(
            "INSERT INTO decisions (id, workspace_id, title, decision_text, status, linked_run_id, origin, created_at, updated_at) "
            "VALUES ('dec-2hop', ?, 'Adopt Run 1', 'Adopt parameters from Run 1', 'accepted', 'run-1', 'user', ?, ?)",
            (workspace_id, t3, t3),
        )

        conn.execute(
            "INSERT INTO freshness_invalidations "
            "(id, workspace_id, superseded_parameter_id, replacement_parameter_id, source_graph_digest, affected_count, unresolved_diagnostic_count, cycle_count, created_at) "
            "VALUES ('inv-1', ?, 'param-1', 'param-2', ?, 2, 0, 0, ?)",
            (workspace_id, "b" * 64, t3),
        )
        for mark_id, ref, kind, rec_id in (
            ("mark-param", "parameter:param-1", "parameter", "param-1"),
            ("mark-run", "simulation_run:run-stale", "simulation_run", "run-stale"),
        ):
            conn.execute(
                "INSERT INTO freshness_marks "
                "(id, workspace_id, invalidation_id, record_ref, record_kind, record_id, reason_code, path_json, path_digest, created_at) "
                "VALUES (?, ?, 'inv-1', ?, ?, ?, 'superseded_parameter', '[]', ?, ?)",
                (mark_id, workspace_id, ref, kind, rec_id, "c" * 64, t3),
            )
        conn.commit()


def test_temporal_graph_memory_enabled_env_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JARVIS_TEMPORAL_GRAPH_MEMORY", raising=False)
    assert temporal_graph_memory_enabled() is True

    for raw in ("", "1", "true", "TRUE", "on", "yes", "maybe"):
        monkeypatch.setenv("JARVIS_TEMPORAL_GRAPH_MEMORY", raw)
        assert temporal_graph_memory_enabled() is True

    for raw in ("0", "false", "FALSE", "off", "no"):
        monkeypatch.setenv("JARVIS_TEMPORAL_GRAPH_MEMORY", raw)
        assert temporal_graph_memory_enabled() is False

    monkeypatch.setenv("JARVIS_TEMPORAL_GRAPH_MEMORY", "0")
    assert temporal_graph_memory_enabled(True) is True
    monkeypatch.setenv("JARVIS_TEMPORAL_GRAPH_MEMORY", "1")
    assert temporal_graph_memory_enabled(False) is False
    monkeypatch.delenv("JARVIS_TEMPORAL_GRAPH_MEMORY", raising=False)
    assert temporal_graph_memory_enabled(False) is False


def test_expand_evidence_1hop_freshness_recency_and_stale_seeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    get_settings.cache_clear()
    try:
        initialize_database()
        _seed_workspace_graph("w1")
        evidence = [
            {
                "source_ref": {
                    "authority_owner": "engineering",
                    "object_type": "parameter",
                    "object_id": "param-1",
                    "workspace_id": "w1",
                }
            }
        ]
        with open_sqlite_connection() as conn:
            summary = expand_evidence_with_temporal_graph(conn, "w1", evidence, max_neighbors=4)
            capped = expand_evidence_with_temporal_graph(conn, "w1", evidence, max_neighbors=2)

        assert summary["enabled"] is True
        assert summary["seed_matches"] == 1
        assert summary["stale_seed_refs"] == ["parameter:param-1"]

        related = summary["related_nodes"]
        refs = [item["ref"] for item in related]
        assert refs == [
            "simulation_run:run-2",
            "simulation_run:run-1",
            "assumption:asm-1",
            "simulation_run:run-stale",
        ]
        assert "decision:dec-2hop" not in refs
        assert related[0]["direction"] == "downstream"
        assert related[2]["direction"] == "upstream"
        assert related[0]["freshness_state"] == "fresh"
        assert related[3]["freshness_state"] == "stale"
        scores = [item["temporal_score"] for item in related]
        assert scores == sorted(scores, reverse=True)
        assert len(capped["related_nodes"]) == 2
    finally:
        get_settings.cache_clear()


def test_query_context_temporal_graph_toggle_and_local_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.delenv("JARVIS_TEMPORAL_GRAPH_MEMORY", raising=False)
    get_settings.cache_clear()
    try:
        initialize_database()
        _seed_workspace_graph("w1")
        text = "Feed Rate parameter 100 kg/h for reactor model"
        doc = IndexDocument(
            source_ref=SourceRef(
                authority_owner="decision_fixture",
                object_type="parameter",
                object_id="param-1",
                workspace_id="w1",
                revision="1",
                content_digest=canonical_digest(text),
            ),
            text=text,
        )
        store = SQLiteIndexStore(documents=lambda: [doc], resolver=lambda ref: doc if ref.object_id == "param-1" else None)
        store.rebuild()

        # Enabled by default on local query -> attaches temporal_graph.
        enabled_res = query_context("Feed Rate", workspace_id="w1", source_scope=("decision_fixture",), store=store)
        assert "temporal_graph" in enabled_res
        tg = enabled_res["temporal_graph"]
        assert tg["enabled"] is True
        assert tg["seed_matches"] == 1
        assert tg["stale_seed_refs"] == ["parameter:param-1"]
        assert [item["ref"] for item in tg["related_nodes"]] == [
            "simulation_run:run-2",
            "simulation_run:run-1",
            "assumption:asm-1",
            "simulation_run:run-stale",
        ]

        # Explicit opt-out via env var or override -> no temporal_graph key and no graph expansion called.
        def _fail_expand(*args, **kwargs):  # type: ignore[no-untyped-def]
            raise AssertionError("expand_evidence_with_temporal_graph must not be called when disabled")

        with monkeypatch.context() as mp:
            import app.modules.ai.temporal_graph_memory as tgm_mod

            mp.setattr(tgm_mod, "expand_evidence_with_temporal_graph", _fail_expand)
            mp.setenv("JARVIS_TEMPORAL_GRAPH_MEMORY", "0")
            disabled_env_res = query_context("Feed Rate", workspace_id="w1", source_scope=("decision_fixture",), store=store)
            assert "temporal_graph" not in disabled_env_res

            mp.delenv("JARVIS_TEMPORAL_GRAPH_MEMORY", raising=False)
            disabled_override_res = query_context(
                "Feed Rate",
                workspace_id="w1",
                source_scope=("decision_fixture",),
                store=store,
                temporal_graph=False,
            )
            assert "temporal_graph" not in disabled_override_res

        # Non-local / cloud query -> never attaches temporal_graph even when explicitly overridden.
        cloud_res = query_context(
            "Feed Rate",
            workspace_id="w1",
            source_scope=("decision_fixture",),
            store=store,
            is_local=False,
            temporal_graph=True,
        )
        assert "temporal_graph" not in cloud_res
    finally:
        get_settings.cache_clear()
