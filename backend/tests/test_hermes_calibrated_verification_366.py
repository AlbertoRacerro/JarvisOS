import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_hermes_saved_plan_362 import _connection

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.agents.hermes.broker_mcp import (
    _BENCH_READ_TOOL,
    _BENCH_RUN_TOOL,
    _JARVIS_BROWSER_PAGE_TOOL,
    _JARVIS_PAPER_PDF_READ_TOOL,
    _JARVIS_PAPER_SEARCH_TOOL,
    _JARVIS_PATENT_READ_TOOL,
    _KNOWLEDGE_READ_TOOL,
    _TURN_PLAN_TOOL,
)
from app.modules.agents.hermes.supervisor import _assemble_turn_prompt
from app.modules.agents.hermes.verification import verify_answer
from app.modules.ai import thread_service
from app.modules.ai.settings import ensure_ai_settings
from app.modules.ai.thread_models import AIThreadCreate, AIThreadSubmit
from app.modules.ai.token_flow_service import create_flow_in_transaction


def test_calibrated_prompt_and_tool_descriptions() -> None:
    prompt = _assemble_turn_prompt("Estimate a value")
    assert "confidence high, medium, or low" in prompt
    assert "unconfirmed" in prompt
    for tool in (_BENCH_READ_TOOL, _BENCH_RUN_TOOL, _JARVIS_BROWSER_PAGE_TOOL,
                 _JARVIS_PAPER_PDF_READ_TOOL, _JARVIS_PAPER_SEARCH_TOOL,
                 _JARVIS_PATENT_READ_TOOL, _KNOWLEDGE_READ_TOOL, _TURN_PLAN_TOOL):
        assert "Prefer" in tool["description"]
        assert len(tool["description"]) <= 200


def test_verification_checks_and_clean_answer() -> None:
    assert verify_answer("Density: 1000 kg/m3; temperature 295 K")["status"] == "passed"
    result = verify_answer("Density: 100 kg/m3; temperature -2 K; components: 60% + 50%; 5 kgqq",
                           [{"density": {"value": 1000, "unit": "kg/m3"}}])
    kinds = {check["kind"] for check in result["checks"]}
    assert kinds == {"unit", "magnitude", "physical_bounds"}
    assert result["warning_count"] == len(result["checks"])
    assert all(len(check["summary"]) <= 200 and "/" not in check["summary"] for check in result["checks"])
    assert verify_answer("The output is 100 kg", [{"value": 1000, "unit": "kg"}])["warning_count"] == 1
    assert verify_answer("Gauge pressure is -1 bar")["status"] == "passed"
    assert verify_answer("Absolute pressure is -1 bar")["status"] == "warnings"


def test_verification_event_projects_to_interaction() -> None:
    connection = _connection()
    connection.execute(
        "INSERT INTO ai_thread_interactions (id, thread_id, request_id, request_digest, interaction_index, "
        "user_text, assistant_text, assistant_text_truncated, flow_id, persistence_state, flow_state, "
        "attempt_count, created_at, updated_at) VALUES "
        "('inter-366', 'thread-362', 'req-366', 'digest', 1, 'Question', 'Answer', 0, 'flow-366', "
        "'captured', 'complete', 1, '2026-01-01T10:00:00+00:00', '2026-01-01T10:00:05+00:00')"
    )
    row = connection.execute("SELECT * FROM ai_thread_interactions WHERE id = 'inter-366'").fetchone()
    assert thread_service._interaction_from_row(row, connection).verification_summary is None
    warning = verify_answer("Temperature -2 K")
    connection.execute(
        "INSERT INTO events VALUES ('evt-366', 'workspace-362', 'hermes.verification_pass', 'jarvis', "
        "'ai_thread_interaction', 'inter-366', ?, '2026-01-01T10:00:05+00:00')",
        (json.dumps(warning),),
    )
    assert thread_service._interaction_from_row(row, connection).verification_summary == warning


def test_verification_crash_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    ensure_ai_settings()
    with open_sqlite_connection() as connection:
        connection.execute(
            "INSERT INTO workspaces (id, name, slug, description, created_at, updated_at) "
            "VALUES ('ws-366', 'Workspace', 'ws-366', '', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        relay_flow_id = create_flow_in_transaction(
            connection, task_kind="general", requested_route_class="local:general", workspace_id="ws-366"
        )
        connection.execute("UPDATE ai_flows SET state = 'complete' WHERE id = ?", (relay_flow_id,))
        connection.commit()

    class _FakeWorker:
        session = None
        turn_tool_outputs: list[dict] = []

    class _FakePool:
        def for_thread(self, _thread_id: str) -> _FakeWorker:
            return _FakeWorker()

        def lock_for(self, _thread_id: str):
            return contextlib.nullcontext()

        def schedule_idle_stop(self, _thread_id: str) -> None:
            return None

    monkeypatch.setattr(thread_service, "_ensure_hermes_thread_session", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        thread_service,
        "_run_work_turn",
        lambda *_a, **_kw: {
            "status": "success",
            "completed": True,
            "flow_id": relay_flow_id,
            "final_response": "Density is 1000 kg/m3.",
        },
    )
    monkeypatch.setattr(
        "app.modules.agents.hermes.verification.verify_answer",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom")),
    )

    thread = thread_service.create_thread(AIThreadCreate(workspace_id="ws-366"))
    result = thread_service.submit_interaction(
        workspace_id="ws-366",
        thread_id=thread.id,
        payload=AIThreadSubmit(
            request_id="req-fail-closed-366",
            prompt="What is the density?",
            route_class="hermes:agent",
            role_id="isaac",
        ),
        app_state=SimpleNamespace(hermes_supervisor=_FakePool()),
        route_availability=[{
            "route_class": "hermes:agent",
            "availability": {"runtime_reachable": True},
            "roles": [{"role_id": "isaac", "available": True}],
        }],
    )

    expected = {"status": "not_verified", "warning_count": 0, "checks": [], "error": "RuntimeError"}
    assert result.interaction.persistence_state == "captured"
    assert result.interaction.assistant_text == "Density is 1000 kg/m3."
    assert result.interaction.verification_summary == expected

    with open_sqlite_connection() as connection:
        event_row = connection.execute(
            "SELECT payload FROM events WHERE event_type = 'hermes.verification_pass' AND target_id = ?",
            (result.interaction.id,),
        ).fetchone()
    assert event_row is not None
    assert json.loads(event_row["payload"]) == expected

    read_back = thread_service.get_thread(workspace_id="ws-366", thread_id=thread.id).interactions[0]
    assert read_back.verification_summary is not None
    assert read_back.verification_summary["status"] == "not_verified"
