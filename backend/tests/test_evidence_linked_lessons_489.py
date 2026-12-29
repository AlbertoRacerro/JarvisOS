"""Offline tests for Spec 489: cause class of a run, checked run link, promotion gate, simulation_reports view."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.ai.agent_contracts import (
    AgentSessionRef,
    StructuredToolCall,
)
from app.modules.ai.record_capture import parse_jarvis_records_block
from app.modules.coding import simulation_reports
from app.modules.coding.simulation_reports import SimulationReportDetail, classify_cause
from app.modules.events.service import utc_now
from app.modules.memory import service as memory_service
from app.modules.memory.models import MemoryProposalCreate
from app.modules.process_stack import draft
from app.modules.workspaces import service as workspace_service
from app.modules.workspaces.models import WorkspaceCreate
from tests.test_overnight_simulation_report_468 import (
    _make_cfd_run,
    _make_dynamic_job,
    _make_steady_solve,
)


@pytest.fixture(autouse=True)
def _init_db() -> None:
    initialize_database()


def _create_ws(name: str) -> str:
    return workspace_service.create_workspace(WorkspaceCreate(name=name, slug=name.lower().replace(" ", "-"))).id


def _report(kind: str, state: str, **over: Any) -> SimulationReportDetail:
    fields: dict[str, Any] = {
        "key": f"{kind}:r1", "workspace_id": "w", "kind": kind, "kind_label": "k", "run_id": "r1",
        "owner_type": "process_draft", "owner_id": "o", "owner_label": "o", "state": state, "owner_state": state,
        "state_label": state, "is_running": state == "running", "is_terminal": state != "running",
        "started_at": None, "ended_at": None, "acknowledged": False, "acknowledged_at": None, "summary": "",
        "links": [], "inputs_status": "available", "outputs_status": "missing", "validity_status": "unavailable",
        "validity_label": "", "logs": {"status": "missing", "note": ""},
    }
    fields.update(over)
    return SimulationReportDetail(**fields)


_CLASSIFY_TABLE = [
    ("cfd_pipe", "running", {}, "running", ""),
    ("cfd_pipe", "interrupted", {}, "computation", "riavvio"),
    ("cfd_pipe", "finished", {"outputs_status": "available", "outputs": {"residual_converged": True}}, "result", ""),
    ("cfd_pipe", "finished", {"outputs_status": "available", "outputs": {"residual_converged": False}},
     "computation", "convergenza"),
    ("cfd_pipe", "finished", {"outputs_status": "missing"}, "computation", "senza risultati"),
    ("process_steady", "finished", {"outputs_status": "available", "outputs": {"status": "converged"}}, "result", ""),
    ("process_steady", "finished", {"outputs_status": "available", "outputs": {"status": "max_iterations"}},
     "computation", "convergenza"),
    ("process_dynamic", "finished", {"outputs_status": "available"}, "result", ""),
    ("process_dynamic", "finished", {"outputs_status": "unreadable"}, "computation", "senza risultati"),
    ("cfd_pipe", "stopped", {}, "user_stopped", ""),
    ("cfd_pipe", "stopped", {"error": "wall time limit timeout"}, "computation", "tempo scaduto"),
    ("cfd_pipe", "failed", {"error": "mesh generation failed"}, "computation", "mesh"),
    ("process_dynamic", "failed", {"error": "Timed out after 900 s"}, "computation", "tempo scaduto"),
    ("process_steady", "stopped", {"explanation": "Solve fermato prima della convergenza."}, "user_stopped", ""),
    ("cfd_pipe", "failed", {"error": "residuals diverged"}, "computation", "convergenza"),
    ("process_steady", "failed", {"error": "runtime_failed"}, "computation", "solver"),
    ("process_dynamic", "failed", {"error": "INTERNAL: unhandled exception"}, "computation", "errore interno"),
    ("process_steady", "failed", {}, "undetermined", "non determinata"),
    ("process_steady", "failed", {"error": "boom"}, "undetermined", "non determinata"),
    ("cfd_pipe", "unknown", {}, "undetermined", "non determinata"),
]


@pytest.mark.parametrize(("kind", "state", "over", "expected", "reason_part"), _CLASSIFY_TABLE)
def test_classify_cause_table(kind: str, state: str, over: dict[str, Any], expected: str, reason_part: str) -> None:
    cause, reason = classify_cause(_report(kind, state, **over))
    assert cause == expected
    assert reason_part in reason
    assert reason


def test_assembled_reports_carry_cause_class_for_all_three_owners() -> None:
    ws = _create_ws("WS Cause")
    draft_id = draft.create_draft(ws, "Bozza")["draft_id"]
    _make_cfd_run(ws, "comp-1", "a" * 32, state="failed", message="mesh generation failed")
    _make_cfd_run(ws, "comp-1", "b" * 32, state="stopped")
    _make_steady_solve(ws, draft_id, "1" * 32, state="finished", status="converged")
    _make_dynamic_job(
        ws, draft_id, "dyn-int", status="failed", with_artifacts=False,
        error={"code": "JOB_INTERRUPTED_BY_RESTART", "message": "interrupted"},
    )
    _make_dynamic_job(ws, draft_id, "dyn-ok", status="succeeded")
    got = {item.key: item.cause_class for item in simulation_reports.list_reports(ws, limit=50).items}
    assert got == {
        "cfd_pipe:" + "a" * 32: "computation",
        "cfd_pipe:" + "b" * 32: "user_stopped",
        "process_steady:" + "1" * 32: "result",
        "process_dynamic:dyn-int": "computation",
        "process_dynamic:dyn-ok": "result",
    }
    detail = simulation_reports.get_report(ws, "cfd_pipe", "a" * 32)
    assert detail.cause_class == "computation"
    assert "mesh" in detail.cause_reason


def _ai_job() -> str:
    job_id = f"job-{uuid4().hex[:8]}"
    with open_sqlite_connection() as connection:
        connection.execute(
            "INSERT INTO ai_jobs (id, created_at, status, task_kind, route_reason_json) VALUES (?, ?, 'succeeded', 'test', '{}')",
            (job_id, utc_now()),
        )
        connection.commit()
    return job_id


def _propose(ws: str, run: str | None, **over: Any) -> Any:
    return memory_service.create_proposal(
        MemoryProposalCreate(
            record_kind="assumption", workspace_id=ws, source_ai_job_id=_ai_job(),
            statement="Il mesh medio basta", source_run=run, **over,
        )
    )


def test_source_run_is_checked_and_stored_as_simulation_run_ref() -> None:
    ws = _create_ws("WS Link")
    other = _create_ws("WS Other")
    _make_steady_solve(ws, draft.create_draft(ws, "Bozza")["draft_id"], "1" * 32, state="finished", status="converged")
    key = "process_steady:" + "1" * 32

    record = _propose(ws, key, source_ref="free text")
    assert record.source_ref == f"simulation_run:{key}"

    for bad in ("process_steady:" + "9" * 32, "nonsense", "cfd_pipe:", "bogus:abc"):
        with pytest.raises(ValueError, match="[Ee]secuzione"):
            _propose(ws, bad)
    with pytest.raises(ValueError, match="non esiste"):
        _propose(other, key)
    with pytest.raises(ValueError, match="solo"):
        memory_service.create_proposal(
            MemoryProposalCreate(
                record_kind="decision", workspace_id=ws, source_ai_job_id=_ai_job(),
                title="t", decision_text="d", source_run=key,
            )
        )
    assert _propose(ws, None, source_ref="paper:xyz").source_ref == "paper:xyz"


def test_records_block_accepts_source_run() -> None:
    block = (
        '```jarvis-records\n{"record_version":"jarvis_records_v0","records":'
        '[{"record_kind":"assumption","statement":"s","source_run":"cfd_pipe:abc"}]}\n```'
    )
    parsed = parse_jarvis_records_block(block)
    assert parsed.error is None
    assert parsed.records[0]["source_run"] == "cfd_pipe:abc"


def test_promotion_gate_refuses_computation_failure_and_allows_result() -> None:
    ws = _create_ws("WS Gate")
    d = draft.create_draft(ws, "Bozza")["draft_id"]
    _make_steady_solve(ws, d, "1" * 32, state="finished", status="converged")
    _make_steady_solve(
        ws, d, "2" * 32, state="failed", status="runtime_failed", with_run_result=False,
        message="solver crashed",
    )
    ok_key = "process_steady:" + "1" * 32
    bad_key = "process_steady:" + "2" * 32

    bad = _propose(ws, bad_key)
    with pytest.raises(ValueError, match="non ha prodotto un risultato"):
        memory_service.promote_record("assumption", bad.id)
    still = [r for r in memory_service.list_proposals(ws) if r.id == bad.id][0]
    assert still.status == "proposed"

    good = _propose(ws, ok_key)
    assert memory_service.promote_record("assumption", good.id).status == "accepted"

    # Re-read at promotion time: a link whose report has vanished is refused, never trusted from cache.
    ghost = _propose(ws, ok_key)
    with open_sqlite_connection() as connection:
        connection.execute(
            "UPDATE assumptions SET source_ref = ? WHERE id = ?", ("simulation_run:process_steady:" + "7" * 32, ghost.id)
        )
        connection.commit()
    with pytest.raises(ValueError, match="non ha prodotto un risultato"):
        memory_service.promote_record("assumption", ghost.id)

    plain = _propose(ws, None, source_ref="paper:xyz")
    assert memory_service.promote_record("assumption", plain.id).status == "accepted"


def _call(arguments: dict[str, Any], workspace_id: str) -> StructuredToolCall:
    now = datetime.now(UTC)
    session = AgentSessionRef(
        jarvis_thread_id="thread-test", hermes_session_id="hermes-session-test", profile_id="isaac",
        workspace_id=workspace_id, generation=1, upstream_revision="a6a705983d77be85fa50121eb5f7768f4f6c321d",
    )
    return StructuredToolCall(
        call_id=str(uuid4()), capability_id="jarvis.knowledge_read", grant_id="g-1", correlation_id="corr-1",
        session_ref=session, arguments=arguments, requested_at=now, deadline_at=now + timedelta(seconds=60),
    )


def test_knowledge_read_simulation_reports_scope_and_bounds() -> None:
    ws = _create_ws("WS View")
    other = _create_ws("WS View Other")
    _make_cfd_run(ws, "comp-1", "a" * 32, state="failed", message="mesh generation failed /home/x/case")
    _make_steady_solve(ws, draft.create_draft(ws, "Bozza")["draft_id"], "1" * 32, state="finished", status="converged")
    _make_steady_solve(other, draft.create_draft(other, "Bozza")["draft_id"], "9" * 32, state="finished", status="converged")

    result, _ = dispatch_knowledge_read_tool(_call({"grant_id": "g-1", "view": "simulation_reports"}, ws), ws, "err")
    assert result is not None
    assert result["view"] == "simulation_reports"
    assert result["count"] == result["total"] == 2
    by_key = {item["key"]: item for item in result["simulation_reports"]}
    assert set(by_key) == {"cfd_pipe:" + "a" * 32, "process_steady:" + "1" * 32}
    assert by_key["cfd_pipe:" + "a" * 32]["cause_class"] == "computation"
    assert by_key["process_steady:" + "1" * 32]["cause_class"] == "result"
    assert "/home/x" not in str(result)
    assert all(set(item) == {"key", "kind", "owner_label", "state", "cause_class", "cause_reason"} for item in by_key.values())

    limited, _ = dispatch_knowledge_read_tool(
        _call({"grant_id": "g-1", "view": "simulation_reports", "limit": 1}, ws), ws, "err"
    )
    assert limited is not None and limited["count"] == 1 and limited["total"] == 2

    for bad_args in ({"limit": True}, {"limit": "many"}):
        refused, error = dispatch_knowledge_read_tool(
            _call({"grant_id": "g-1", "view": "simulation_reports", **bad_args}, ws), ws, "err"
        )
        assert refused is None and error == "invalid_arguments"

    denied, error = dispatch_knowledge_read_tool(
        _call({"grant_id": "g-1", "view": "simulation_reports", "workspace_id": other}, ws), ws, "err"
    )
    assert denied is None and error == "cross_workspace_denied"
