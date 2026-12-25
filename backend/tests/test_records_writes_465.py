"""Spec 465 (ASSISTANT-RECORDS-WRITES-1) backend acceptance tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.bootstrap import initialize_storage
from app.core.config import get_settings
from app.core.database import initialize_database, open_sqlite_connection
from app.core.schema import CURRENT_SCHEMA_MIGRATION_ID
from app.main import create_app
from app.modules.agents.hermes.supervisor import HermesSupervisor, dispatch_tool, refusal_message
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.ai.thread_service import _install_surface_grants, _turn_tools
from app.modules.development.links import add_object_link
from app.modules.development.service import (
    DevelopmentError,
    delete_roadmap_item,
    get_roadmap_item,
    list_calendar_allocations,
    list_roadmap_items,
    update_roadmap_item,
)
from app.modules.modeling.models import DecisionCreate, DecisionProjectUpdate
from app.modules.modeling.project_knowledge_owner import (
    update_decision_in_transaction,
)
from app.modules.modeling.service import create_decision, list_decisions
from app.modules.workspace_actions import service as wa_service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest, SurfaceBrief, SurfaceRef
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace


@pytest.fixture()
def workspace_id(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    get_settings.cache_clear()
    initialize_storage(seed_default=True)
    ws = create_workspace(WorkspaceCreate(name="Records 465", slug="records-465"))
    return ws.id


def _origin(*, interaction_id: str = "inter-465", ai_job_id: str | None = "job-465") -> ActionOrigin:
    return ActionOrigin(
        kind="local",
        thread_id="thread-465",
        interaction_id=interaction_id,
        model="local-agent",
        ai_job_id=ai_job_id,
    )


def _future_date(days: int = 5) -> str:
    return (datetime.now(UTC).date() + timedelta(days=days)).isoformat()


def _past_date(days: int = 2) -> str:
    return (datetime.now(UTC).date() - timedelta(days=days)).isoformat()


# ---------------------------------------------------------------- AC1: Development immediate write
def test_ac1_development_roadmap_and_reminder_immediate(workspace_id: str) -> None:
    target_date = _future_date(7)
    today = datetime.now(UTC).date().isoformat()
    req = ActionRequest.model_validate(
        {
            "surface": "development",
            "base_revision": "current",
            "actions": [
                {
                    "op": "add_roadmap_item",
                    "title": "Order silicone tubing",
                    "item_type": "Procurement",
                    "priority": "High",
                    "description": "12 mm ID food-grade tubing",
                    "cannot_start_before": today,
                    "must_finish_before": target_date,
                    "done_when": "PO confirmed by supplier",
                    "user_words": "ricordami venerdì di ordinare i tubi",
                    "said_on": today,
                },
                {
                    "op": "add_reminder",
                    "title": "Order silicone tubing reminder",
                    "date": target_date,
                    "time": "09:30",
                    "timezone": "Europe/Rome",
                    "description": "Confirm lead time before noon",
                    "roadmap_item_id": 0,
                },
                {
                    "op": "add_reminder",
                    "title": "Check delivery all-day",
                    "date": _future_date(10),
                    "timezone": "Europe/Rome",
                },
            ],
        }
    )
    outcome = wa_service.submit(workspace_id, req, _origin())
    assert outcome.tier == "immediate"
    assert outcome.state == "applied"
    assert outcome.undo_available is True

    items = list_roadmap_items(workspace_id)
    assert len(items) == 1
    item = items[0]
    assert item["title"] == "Order silicone tubing"
    assert item["created_by"] == "assistant"
    assert item["must_finish_before"] == target_date
    assert "ricordami venerdì di ordinare i tubi" in str(item["notes"])
    assert today in str(item["notes"])

    allocs = list_calendar_allocations(workspace_id)
    assert len(allocs) == 2
    timed = next(a for a in allocs if a["title"] == "Order silicone tubing reminder")
    all_day = next(a for a in allocs if a["title"] == "Check delivery all-day")
    assert timed["created_by"] == "assistant"
    assert timed["event_type"] == "reminder"
    assert timed["roadmap_item_id"] == item["id"]
    assert timed["all_day"] is False
    assert (
        datetime.fromisoformat(str(timed["end_instant"]))
        - datetime.fromisoformat(str(timed["start_instant"]))
    ) == timedelta(minutes=15)
    assert all_day["all_day"] is True
    assert (
        datetime.fromisoformat(str(all_day["end_instant"]))
        - datetime.fromisoformat(str(all_day["start_instant"]))
    ) == timedelta(days=1)

    rendered = "\n".join(f"{c.label}: {c.before} -> {c.after}" for c in outcome.changes)
    assert "Order silicone tubing" in rendered
    assert "PO confirmed by supplier" in rendered
    assert "ricordami venerdì di ordinare i tubi" in rendered
    assert "09:30" in rendered and "09:45" in rendered and "Europe/Rome" in rendered
    assert str(item["id"]) in rendered


# ---------------------------------------------------------------- AC2: Decisions immediate write
def test_ac2_decisions_create_supersede_and_set_state_in_one_tx(workspace_id: str) -> None:
    existing = create_decision(
        workspace_id,
        DecisionCreate(title="Initial manifold material", decision_text="Consider PVC"),
    )
    client = TestClient(create_app())

    req = ActionRequest.model_validate(
        {
            "surface": "decisions",
            "base_revision": "current",
            "actions": [
                {
                    "op": "record_decision",
                    "title": "Use 316L manifold",
                    "decision_text": "Fabricate manifold in 316L stainless steel.",
                    "rationale": "Resists sterilization cycle.",
                    "ledger_state": "working",
                },
                {
                    "op": "record_decision",
                    "title": "Use HDPE manifold",
                    "decision_text": "Switch prototype manifold to HDPE.",
                    "ledger_state": "superseded",
                    "ledger_reason": "Replaced by stainless steel for temperature margin.",
                    "superseded_by": 0,
                },
                {
                    "op": "set_decision_state",
                    "decision_id": existing.id,
                    "expected_updated_at": existing.updated_at,
                    "ledger_state": "parked",
                    "reopen_condition": "Reopen if cost exceeds budget by 30%.",
                },
            ],
        }
    )
    outcome = wa_service.submit(workspace_id, req, _origin(ai_job_id="ai-job-465-dec"))
    assert outcome.tier == "immediate"
    assert outcome.state == "applied"
    assert outcome.undo_available is True

    decisions = {d.title: d for d in list_decisions(workspace_id)}
    assert set(decisions) == {"Initial manifold material", "Use 316L manifold", "Use HDPE manifold"}

    d_steel = decisions["Use 316L manifold"]
    assert d_steel.origin == "assistant"
    assert d_steel.source_ai_job_id == "ai-job-465-dec"
    assert d_steel.status == "accepted"
    assert d_steel.ledger_state == "working"

    d_hdpe = decisions["Use HDPE manifold"]
    assert d_hdpe.origin == "assistant"
    assert d_hdpe.source_ai_job_id == "ai-job-465-dec"
    assert d_hdpe.status == "accepted"
    assert d_hdpe.ledger_state == "superseded"
    assert d_hdpe.superseded_by_decision_id == d_steel.id

    d_old = decisions["Initial manifold material"]
    assert d_old.ledger_state == "parked"
    assert d_old.reopen_condition == "Reopen if cost exceeds budget by 30%."

    # Immediately visible via HTTP GET /workspaces/{id}/decisions without un-reconciled working revision
    resp = client.get(f"/workspaces/{workspace_id}/decisions")
    assert resp.status_code == 200
    assert len(resp.json()) == 3
    with open_sqlite_connection(read_only=True) as conn:
        working_revs = conn.execute(
            "SELECT COUNT(*) AS cnt FROM project_knowledge_revisions WHERE workspace_id = ? AND state = 'working'",
            (workspace_id,),
        ).fetchone()
        assert int(working_revs["cnt"]) == 0


# ---------------------------------------------------------------- AC3: Atomic rollback on injected failure
def test_ac3_injected_failure_rolls_back_development_and_decisions(
    workspace_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Development: failure injected on _store after owner writes
    monkeypatch.setattr(
        wa_service,
        "_store",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("injected store failure")),
    )
    dev_req = ActionRequest.model_validate(
        {
            "surface": "development",
            "base_revision": "current",
            "actions": [
                {"op": "add_roadmap_item", "title": "Should roll back", "item_type": "Task"},
                {"op": "add_reminder", "title": "Reminder roll back", "date": _future_date(3), "timezone": "UTC", "roadmap_item_id": 0},
            ],
        }
    )
    with pytest.raises(RuntimeError, match="injected store failure"):
        wa_service.submit(workspace_id, dev_req, _origin(interaction_id="inter-rb-dev"))
    assert list_roadmap_items(workspace_id) == []
    assert list_calendar_allocations(workspace_id) == []
    with open_sqlite_connection(read_only=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM workspace_actions WHERE workspace_id = ?", (workspace_id,)).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE workspace_id = ? AND event_type LIKE 'development.%'",
            (workspace_id,),
        ).fetchone()[0] == 0

    # 2. Decisions: failure injected on _store after decision owner writes
    pre = create_decision(workspace_id, DecisionCreate(title="Baseline", decision_text="Keep baseline"))
    dec_req = ActionRequest.model_validate(
        {
            "surface": "decisions",
            "base_revision": "current",
            "actions": [
                {
                    "op": "record_decision",
                    "title": "Rolled back decision",
                    "decision_text": "Must not persist.",
                    "ledger_state": "working",
                },
                {
                    "op": "set_decision_state",
                    "decision_id": pre.id,
                    "expected_updated_at": pre.updated_at,
                    "ledger_state": "discarded",
                    "ledger_reason": "Must not persist.",
                },
            ],
        }
    )
    with pytest.raises(RuntimeError, match="injected store failure"):
        wa_service.submit(workspace_id, dec_req, _origin(interaction_id="inter-rb-dec"))
    decs = list_decisions(workspace_id)
    assert len(decs) == 1
    assert decs[0].id == pre.id
    assert decs[0].ledger_state is None
    with open_sqlite_connection(read_only=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM workspace_actions WHERE workspace_id = ?", (workspace_id,)).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE workspace_id = ? AND event_type = 'DecisionCanonicalEdited'",
            (workspace_id,),
        ).fetchone()[0] == 0


# ---------------------------------------------------------------- AC4: Stale set_decision_state
def test_ac4_stale_set_decision_state_writes_nothing(workspace_id: str) -> None:
    dec = create_decision(workspace_id, DecisionCreate(title="Pump head", decision_text="Use 4 bar"))
    stale_ts = "2000-01-01T00:00:00+00:00"
    req = ActionRequest.model_validate(
        {
            "surface": "decisions",
            "base_revision": "current",
            "actions": [
                {
                    "op": "record_decision",
                    "title": "New pump option",
                    "decision_text": "Should also roll back.",
                    "ledger_state": "working",
                },
                {
                    "op": "set_decision_state",
                    "decision_id": dec.id,
                    "expected_updated_at": stale_ts,
                    "ledger_state": "parked",
                    "reopen_condition": "Wait for test bench",
                },
            ],
        }
    )
    outcome = wa_service.submit(workspace_id, req, _origin(interaction_id="inter-stale"))
    assert outcome.state == "stale"
    assert outcome.reason_code == "stale"
    assert outcome.undo_available is False
    decs = list_decisions(workspace_id)
    assert len(decs) == 1
    assert decs[0].ledger_state is None


# ---------------------------------------------------------------- AC5: Refusals
def test_ac5_refusals_write_nothing(workspace_id: str) -> None:
    dec = create_decision(workspace_id, DecisionCreate(title="Existing", decision_text="Keep"))

    # Missing ledger_reason for discarded
    r1 = wa_service.submit(
        workspace_id,
        ActionRequest.model_validate(
            {
                "surface": "decisions",
                "base_revision": "current",
                "actions": [
                    {"op": "record_decision", "title": "Bad", "decision_text": "X", "ledger_state": "discarded"}
                ],
            }
        ),
        _origin(interaction_id="inter-r1"),
    )
    assert r1.state == "refused" and r1.reason_code == "missing_ledger_reason"

    # Missing reopen_condition for parked
    r2 = wa_service.submit(
        workspace_id,
        ActionRequest.model_validate(
            {
                "surface": "decisions",
                "base_revision": "current",
                "actions": [
                    {
                        "op": "set_decision_state",
                        "decision_id": dec.id,
                        "expected_updated_at": dec.updated_at,
                        "ledger_state": "parked",
                    }
                ],
            }
        ),
        _origin(interaction_id="inter-r2"),
    )
    assert r2.state == "refused" and r2.reason_code == "missing_reopen_condition"

    # Self / forward / out-of-range superseded_by index
    for bad_idx in (0, 1, 99, -1):
        r_sup = wa_service.submit(
            workspace_id,
            ActionRequest.model_validate(
                {
                    "surface": "decisions",
                    "base_revision": "current",
                    "actions": [
                        {
                            "op": "record_decision",
                            "title": "Self sup",
                            "decision_text": "X",
                            "ledger_state": "superseded",
                            "ledger_reason": "Superseded",
                            "superseded_by": bad_idx,
                        }
                    ],
                }
            ),
            _origin(interaction_id=f"inter-sup-{bad_idx}"),
        )
        assert r_sup.state == "refused" and r_sup.reason_code == "invalid_superseded_by"

    # Mixed-owner request refused at ActionRequest validation
    with pytest.raises(ValueError, match="development surface"):
        ActionRequest.model_validate(
            {
                "surface": "development",
                "base_revision": "current",
                "actions": [
                    {"op": "add_roadmap_item", "title": "Task", "item_type": "Task"},
                    {"op": "record_decision", "title": "Dec", "decision_text": "X", "ledger_state": "working"},
                ],
            }
        )

    # Past reminder
    r_past = wa_service.submit(
        workspace_id,
        ActionRequest.model_validate(
            {
                "surface": "development",
                "base_revision": "current",
                "actions": [
                    {"op": "add_reminder", "title": "Old", "date": _past_date(2), "timezone": "Europe/Rome"}
                ],
            }
        ),
        _origin(interaction_id="inter-past"),
    )
    assert r_past.state == "refused" and r_past.reason_code == "reminder_in_past"

    # Non-existent DST spring-forward local time (2026-03-29 02:30 in Europe/Rome does not exist)
    # Use a future DST transition year if needed; 2027-03-28 02:30 in Europe/Rome is guaranteed future from 2026-12!
    r_gap = wa_service.submit(
        workspace_id,
        ActionRequest.model_validate(
            {
                "surface": "development",
                "base_revision": "current",
                "actions": [
                    {
                        "op": "add_reminder",
                        "title": "DST gap",
                        "date": "2027-03-28",
                        "time": "02:30",
                        "timezone": "Europe/Rome",
                    }
                ],
            }
        ),
        _origin(interaction_id="inter-gap"),
    )
    assert r_gap.state == "refused" and r_gap.reason_code == "local_time_nonexistent"

    # Ambiguous DST fall-back local time (2027-10-31 02:30 in Europe/Rome is ambiguous)
    r_fold = wa_service.submit(
        workspace_id,
        ActionRequest.model_validate(
            {
                "surface": "development",
                "base_revision": "current",
                "actions": [
                    {
                        "op": "add_reminder",
                        "title": "DST fold",
                        "date": "2027-10-31",
                        "time": "02:30",
                        "timezone": "Europe/Rome",
                    }
                ],
            }
        ),
        _origin(interaction_id="inter-fold"),
    )
    assert r_fold.state == "refused" and r_fold.reason_code == "local_time_ambiguous"

    # Future said_on
    r_future_said = wa_service.submit(
        workspace_id,
        ActionRequest.model_validate(
            {
                "surface": "development",
                "base_revision": "current",
                "actions": [
                    {
                        "op": "add_roadmap_item",
                        "title": "Future note",
                        "item_type": "Task",
                        "user_words": "order pumps",
                        "said_on": _future_date(3),
                    }
                ],
            }
        ),
        _origin(interaction_id="inter-said-future"),
    )
    assert r_future_said.state == "refused" and r_future_said.reason_code == "future_said_on"

    # Secret-like text refused and redacted
    secret = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"
    r_secret = wa_service.submit(
        workspace_id,
        ActionRequest.model_validate(
            {
                "surface": "decisions",
                "base_revision": "current",
                "actions": [
                    {
                        "op": "record_decision",
                        "title": "Credential",
                        "decision_text": f"Use token {secret}",
                        "ledger_state": "working",
                    }
                ],
            }
        ),
        _origin(interaction_id="inter-secret"),
    )
    assert r_secret.state == "refused" and r_secret.reason_code == "secret_detected"
    assert secret not in json.dumps(r_secret.model_dump(mode="json"))

    assert list_roadmap_items(workspace_id) == []
    assert list_calendar_allocations(workspace_id) == []
    assert len(list_decisions(workspace_id)) == 1


# ---------------------------------------------------------------- AC6: Undo + stale/blocked guards
def test_ac6_undo_development_and_refusals(workspace_id: str) -> None:
    # Happy path undo removes reminder first then roadmap item
    req = ActionRequest.model_validate(
        {
            "surface": "development",
            "base_revision": "current",
            "actions": [
                {"op": "add_roadmap_item", "title": "Buy valves", "item_type": "Procurement"},
                {"op": "add_reminder", "title": "Call valve vendor", "date": _future_date(4), "timezone": "UTC", "roadmap_item_id": 0},
            ],
        }
    )
    outcome = wa_service.submit(workspace_id, req, _origin(interaction_id="inter-undo-dev-1"))
    assert len(list_roadmap_items(workspace_id)) == 1
    assert len(list_calendar_allocations(workspace_id)) == 1

    undone = wa_service.undo(workspace_id, outcome.action_id)
    assert undone.state == "undone"
    assert undone.undo_available is False
    assert list_roadmap_items(workspace_id) == []
    assert list_calendar_allocations(workspace_id) == []

    # Undo refused after editing roadmap item (revision != 1)
    outcome2 = wa_service.submit(
        workspace_id,
        ActionRequest.model_validate(
            {
                "surface": "development",
                "base_revision": "current",
                "actions": [{"op": "add_roadmap_item", "title": "Edited task", "item_type": "Task"}],
            }
        ),
        _origin(interaction_id="inter-undo-dev-2"),
    )
    item2 = list_roadmap_items(workspace_id)[0]
    from app.modules.development.models import RoadmapItemUpdate

    update_roadmap_item(
        str(item2["id"]),
        RoadmapItemUpdate(workspace_id=workspace_id, expected_revision=1, title="User renamed", actor="operator"),
    )
    with pytest.raises(wa_service.ActionError) as exc_stale:
        wa_service.undo(workspace_id, outcome2.action_id)
    assert exc_stale.value.code == "stale"
    assert get_roadmap_item(workspace_id, str(item2["id"]))["title"] == "User renamed"

    # Undo refused when roadmap_object_links references the roadmap item (never raw IntegrityError)
    outcome3 = wa_service.submit(
        workspace_id,
        ActionRequest.model_validate(
            {
                "surface": "development",
                "base_revision": "current",
                "actions": [{"op": "add_roadmap_item", "title": "Linked task", "item_type": "Task"}],
            }
        ),
        _origin(interaction_id="inter-undo-dev-3"),
    )
    item3 = next(i for i in list_roadmap_items(workspace_id) if i["title"] == "Linked task")
    linked_dec = create_decision(workspace_id, DecisionCreate(title="Linked dec", decision_text="Reference"))
    add_object_link(workspace_id, str(item3["id"]), "decision", linked_dec.id, "operator")
    with pytest.raises(DevelopmentError) as dev_blocked:
        delete_roadmap_item(workspace_id, str(item3["id"]), 1, "operator")
    assert dev_blocked.value.code == "roadmap_item_delete_blocked"
    with pytest.raises(wa_service.ActionError) as exc_link:
        wa_service.undo(workspace_id, outcome3.action_id)
    assert exc_link.value.code == "undo_conflict"
    assert get_roadmap_item(workspace_id, str(item3["id"]))["title"] == "Linked task"


def test_ac6_undo_decisions_and_stale_guard(workspace_id: str) -> None:
    pre = create_decision(
        workspace_id,
        DecisionCreate(title="Reactor type", decision_text="Tubular", ledger_state="working"),
    )
    req = ActionRequest.model_validate(
        {
            "surface": "decisions",
            "base_revision": "current",
            "actions": [
                {
                    "op": "record_decision",
                    "title": "Use glass tubes",
                    "decision_text": "Borosilicate tubes.",
                    "ledger_state": "working",
                },
                {
                    "op": "record_decision",
                    "title": "Use PMMA tubes",
                    "decision_text": "Acrylic tubes.",
                    "ledger_state": "superseded",
                    "ledger_reason": "Replaced by borosilicate.",
                    "superseded_by": 0,
                },
                {
                    "op": "set_decision_state",
                    "decision_id": pre.id,
                    "expected_updated_at": pre.updated_at,
                    "ledger_state": "parked",
                    "reopen_condition": "Wait for optical test.",
                },
            ],
        }
    )
    outcome = wa_service.submit(workspace_id, req, _origin(interaction_id="inter-undo-dec-1"))
    assert len(list_decisions(workspace_id)) == 3

    undone = wa_service.undo(workspace_id, outcome.action_id)
    assert undone.state == "undone"
    assert undone.undo_available is False

    active = list_decisions(workspace_id)
    assert [d.id for d in active] == [pre.id]
    assert active[0].ledger_state == "working"
    assert active[0].reopen_condition is None
    assert len(list_decisions(workspace_id, include_retired=True)) == 3

    # Undo refused if decision was edited externally after apply
    outcome2 = wa_service.submit(
        workspace_id,
        ActionRequest.model_validate(
            {
                "surface": "decisions",
                "base_revision": "current",
                "actions": [
                    {
                        "op": "set_decision_state",
                        "decision_id": pre.id,
                        "expected_updated_at": active[0].updated_at,
                        "ledger_state": "discarded",
                        "ledger_reason": "Too fragile",
                    }
                ],
            }
        ),
        _origin(interaction_id="inter-undo-dec-2"),
    )
    edited_now = list_decisions(workspace_id)[0]
    with open_sqlite_connection() as conn:
        update_decision_in_transaction(
            conn,
            pre.id,
            DecisionProjectUpdate(
                workspace_id=workspace_id,
                expected_updated_at=edited_now.updated_at,
                decision_text="Operator updated text",
            ),
        )
        conn.commit()
    with pytest.raises(wa_service.ActionError) as exc_stale:
        wa_service.undo(workspace_id, outcome2.action_id)
    assert exc_stale.value.code == "stale"
    assert list_decisions(workspace_id)[0].decision_text == "Operator updated text"


# ---------------------------------------------------------------- AC7 & AC8: Hermes grants, 7-tool budget, dispatch & read bounds
def test_ac7_hermes_grants_turn_tools_and_dispatch(workspace_id: str) -> None:
    for surface in ("none", "process", "bluecad", "studio", "versions"):
        worker = SimpleNamespace(live_grants={}, step_deadline_seconds=240, turn_cap=10)
        brief = SurfaceBrief(
            surface=surface,
            route_id="none" if surface == "none" else f"design-{surface}",
            workspace_id=workspace_id,
            base_revision="rev-1",
            draft_id="d-1" if surface in {"process", "studio"} else None,
            candidate_id="c-1" if surface == "bluecad" else None,
            summary="s",
            selected=[],
            text="t",
            digest="sha256:" + "0" * 64,
        )
        text = _install_surface_grants(worker, workspace_id, "thread-465", SurfaceRef(route_id=brief.route_id), brief)
        caps = {g.capability_id for g in worker.live_grants.values()}
        assert {"jarvis.records_read", "jarvis.records_act", "jarvis.calc_run"} <= caps
        assert "jarvis_records_read" in text and "jarvis_records_act" in text
        if surface != "none":
            assert f"jarvis.{surface}_read" in caps and f"jarvis.{surface}_act" in caps

        for prompt in (
            "ricordami venerdì di ordinare i tubi",
            "segna questa decisione come parked",
            "my project decisions and roadmap",
        ):
            tools = _turn_tools(surface, prompt)
            assert len(tools) <= 7
            assert "mcp__jarvis__jarvis_records_read" in tools
            assert "mcp__jarvis__jarvis_records_act" in tools

    # Dispatch jarvis_records_act + jarvis_records_read via Hermes tool dispatcher
    worker = HermesSupervisor("unused")
    worker.selected_turn_route = lambda: "local:test"  # type: ignore[method-assign]
    brief = SurfaceBrief(
        surface="none",
        route_id="none",
        workspace_id=workspace_id,
        summary="none",
        text="none",
        digest="sha256:" + "0" * 64,
    )
    _install_surface_grants(worker, workspace_id, "thread-465", SurfaceRef(route_id="none"), brief)
    read_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.records_read")
    act_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.records_act")
    session = AgentSessionRef(
        jarvis_thread_id="thread-465",
        hermes_session_id="hermes-465",
        profile_id="isaac",
        workspace_id=workspace_id,
        generation=1,
        upstream_revision="test",
    )
    now = datetime.now(UTC)

    # Mixed-owner call via tool returns refused without writing
    mixed_res = dispatch_tool(
        StructuredToolCall(
            call_id="c-mix",
            capability_id="jarvis.records_act",
            grant_id=act_grant.grant_id,
            correlation_id="corr-mix",
            session_ref=session,
            arguments={
                "actions": [
                    {"op": "add_roadmap_item", "title": "T", "item_type": "Task"},
                    {"op": "record_decision", "title": "D", "decision_text": "X", "ledger_state": "working"},
                ]
            },
            requested_at=now,
            deadline_at=now + timedelta(seconds=60),
        ),
        live_grants=worker.live_grants,
        interaction_id="inter-tool-mix",
    )
    assert mixed_res.status == "succeeded"
    assert mixed_res.result["state"] == "refused"
    assert mixed_res.result["reason_code"] == "mixed_owner_request"

    # Create parked decision via jarvis_records_act with ai_job_id propagated
    act_res = dispatch_tool(
        StructuredToolCall(
            call_id="c-act",
            capability_id="jarvis.records_act",
            grant_id=act_grant.grant_id,
            correlation_id="corr-act",
            session_ref=session,
            arguments={
                "actions": [
                    {
                        "op": "record_decision",
                        "title": "Valve supplier",
                        "decision_text": "Hold valve selection",
                        "ledger_state": "parked",
                        "reopen_condition": "After pressure drop test",
                    }
                ]
            },
            requested_at=now,
            deadline_at=now + timedelta(seconds=60),
        ),
        live_grants=worker.live_grants,
        interaction_id="inter-tool-1",
        ai_job_id="ai-job-hermes-1",
    )
    assert act_res.status == "succeeded"
    assert act_res.result["state"] == "applied"
    assert act_res.result["applied"] is True
    assert act_res.result["undo_available"] is True

    read_res = dispatch_tool(
        StructuredToolCall(
            call_id="c-read",
            capability_id="jarvis.records_read",
            grant_id=read_grant.grant_id,
            correlation_id="corr-read",
            session_ref=session,
            arguments={},
            requested_at=now,
            deadline_at=now + timedelta(seconds=60),
        ),
        live_grants=worker.live_grants,
    )
    assert read_res.status == "succeeded"
    decs = read_res.result["decisions"]["items"]
    assert len(decs) == 1
    assert decs[0]["origin"] == "assistant"
    assert decs[0]["source_ai_job_id"] == "ai-job-hermes-1"
    assert decs[0]["ledger_state"] == "parked"
    assert decs[0]["reopen_condition"] == "After pressure drop test"

    # Cross-workspace grant denied
    foreign_session = session.model_copy(update={"workspace_id": "other-ws"})
    denied = dispatch_tool(
        StructuredToolCall(
            call_id="c-den",
            capability_id="jarvis.records_read",
            grant_id=read_grant.grant_id,
            correlation_id="corr-den",
            session_ref=foreign_session,
            arguments={},
            requested_at=now,
            deadline_at=now + timedelta(seconds=60),
        ),
        live_grants=worker.live_grants,
    )
    assert denied.status == "refused" and denied.error_code == "capability_denied"
    assert refusal_message(
        StructuredToolCall(
            call_id="c-den",
            capability_id="jarvis.records_read",
            grant_id=read_grant.grant_id,
            correlation_id="corr-den",
            session_ref=foreign_session,
            arguments={},
            requested_at=now,
            deadline_at=now + timedelta(seconds=60),
        ),
        "capability_denied",
    )


def test_ac8_records_read_bounds_and_ordering(workspace_id: str) -> None:
    # Seed 55 open roadmap items + 2 Done/Cancelled, 55 upcoming reminders + 1 beyond 30d + 1 past,
    # 105 active decisions + 1 retired decision.
    now_utc = datetime.now(UTC)
    with open_sqlite_connection() as conn:
        for i in range(55):
            due = (now_utc.date() + timedelta(days=60 - i)).isoformat() if i < 52 else None
            conn.execute(
                """
                INSERT INTO roadmap_items (id, workspace_id, title, item_type, status, priority, must_finish_before, created_by, created_at, updated_at, revision)
                VALUES (?, ?, ?, 'Task', 'Planned', 'Normal', ?, 'assistant', ?, ?, 1)
                """,
                (f"rm-{i:03d}", workspace_id, f"Task {i:03d}", due, f"2026-12-01T00:00:{i:02d}+00:00", f"2026-12-01T00:00:{i:02d}+00:00"),
            )
        for status, idx in (("Done", 901), ("Cancelled", 902)):
            conn.execute(
                """
                INSERT INTO roadmap_items (id, workspace_id, title, item_type, status, priority, created_by, created_at, updated_at, revision)
                VALUES (?, ?, ?, 'Task', ?, 'Normal', 'user', '2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00', 1)
                """,
                (f"rm-{idx}", workspace_id, f"Closed {status}", status),
            )
        for i in range(55):
            start = (now_utc + timedelta(hours=2 + i * 6)).isoformat()
            end = (now_utc + timedelta(hours=2 + i * 6, minutes=15)).isoformat()
            conn.execute(
                """
                INSERT INTO calendar_allocations (id, workspace_id, title, event_type, start_instant, end_instant, timezone, all_day, deadline, created_by, created_at, updated_at, revision)
                VALUES (?, ?, ?, 'reminder', ?, ?, 'UTC', 0, 0, 'assistant', ?, ?, 1)
                """,
                (f"rem-{i:03d}", workspace_id, f"Rem {i:03d}", start, end, now_utc.isoformat(), now_utc.isoformat()),
            )
        # Past and >30d reminders must be excluded
        conn.execute(
            """
            INSERT INTO calendar_allocations (id, workspace_id, title, event_type, start_instant, end_instant, timezone, all_day, deadline, created_by, created_at, updated_at, revision)
            VALUES ('rem-past', ?, 'Past', 'reminder', ?, ?, 'UTC', 0, 0, 'assistant', ?, ?, 1)
            """,
            (workspace_id, (now_utc - timedelta(days=2)).isoformat(), (now_utc - timedelta(days=2, hours=-1)).isoformat(), now_utc.isoformat(), now_utc.isoformat()),
        )
        conn.execute(
            """
            INSERT INTO calendar_allocations (id, workspace_id, title, event_type, start_instant, end_instant, timezone, all_day, deadline, created_by, created_at, updated_at, revision)
            VALUES ('rem-far', ?, 'Far', 'reminder', ?, ?, 'UTC', 0, 0, 'assistant', ?, ?, 1)
            """,
            (workspace_id, (now_utc + timedelta(days=35)).isoformat(), (now_utc + timedelta(days=35, hours=1)).isoformat(), now_utc.isoformat(), now_utc.isoformat()),
        )
        for i in range(105):
            ts = (now_utc - timedelta(minutes=200 - i)).isoformat()
            conn.execute(
                """
                INSERT INTO decisions (id, workspace_id, title, decision_text, status, origin, basis_lifecycle_state, ledger_state, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'accepted', 'assistant', 'active', 'working', ?, ?)
                """,
                (f"dec-{i:03d}", workspace_id, f"Dec {i:03d}", f"Text {i:03d}", ts, ts),
            )
        conn.execute(
            """
            INSERT INTO decisions (id, workspace_id, title, decision_text, status, origin, basis_lifecycle_state, ledger_state, created_at, updated_at)
            VALUES ('dec-retired', ?, 'Retired Dec', 'Old', 'accepted', 'assistant', 'retired', 'working', ?, ?)
            """,
            (workspace_id, now_utc.isoformat(), now_utc.isoformat()),
        )
        conn.commit()

    worker = SimpleNamespace(live_grants={}, selected_turn_route=lambda: "local:test")
    _install_surface_grants(
        worker,
        workspace_id,
        "thread-bounds",
        SurfaceRef(route_id="none"),
        SurfaceBrief(surface="none", route_id="none", workspace_id=workspace_id, summary="s", text="t", digest="sha256:" + "0" * 64),
    )
    grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.records_read")
    res = dispatch_tool(
        StructuredToolCall(
            call_id="c-bounds",
            capability_id="jarvis.records_read",
            grant_id=grant.grant_id,
            correlation_id="corr-bounds",
            session_ref=AgentSessionRef(
                jarvis_thread_id="thread-bounds",
                hermes_session_id="h-bounds",
                profile_id="isaac",
                workspace_id=workspace_id,
                generation=1,
                upstream_revision="test",
            ),
            arguments={},
            requested_at=now_utc,
            deadline_at=now_utc + timedelta(seconds=60),
        ),
        live_grants=worker.live_grants,
    )
    assert res.status == "succeeded"
    body = res.result
    assert "truncated" in body["notice"].lower()
    assert body["roadmap_items"]["total"] == 55
    assert body["roadmap_items"]["truncated"] is True
    assert len(body["roadmap_items"]["items"]) == 50
    assert all(item["status"] not in {"Done", "Cancelled"} for item in body["roadmap_items"]["items"])
    # Earliest must_finish_before comes first
    dates = [item["must_finish_before"] for item in body["roadmap_items"]["items"] if item["must_finish_before"]]
    assert dates == sorted(dates)

    assert body["reminders"]["total"] == 55
    assert body["reminders"]["truncated"] is True
    assert len(body["reminders"]["items"]) == 50
    assert all(r["id"] not in {"rem-past", "rem-far"} for r in body["reminders"]["items"])

    assert body["decisions"]["total"] == 105
    assert body["decisions"]["truncated"] is True
    assert len(body["decisions"]["items"]) == 100
    assert all(d["id"] != "dec-retired" for d in body["decisions"]["items"])
    assert body["decisions"]["items"][0]["id"] == "dec-104"


# ---------------------------------------------------------------- AC9: Additive migration 0046
def test_ac9_migration_0046_preserves_existing_decisions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "legacy-root"))
    get_settings.cache_clear()
    initialize_database()
    with open_sqlite_connection() as conn:
        conn.execute(
            "INSERT INTO workspaces (id, name, slug, status, created_at, updated_at) "
            "VALUES ('w-legacy', 'Legacy', 'legacy', 'active', 't0', 't0')"
        )
        conn.execute(
            "INSERT INTO decisions (id, workspace_id, title, decision_text, status, origin, basis_lifecycle_state, created_at, updated_at) "
            "VALUES ('d-legacy', 'w-legacy', 'Legacy Decision', 'Keep existing pump', 'accepted', 'user', 'active', 't0', 't0')"
        )
        for col in ("ledger_state", "ledger_reason", "reopen_condition", "superseded_by_decision_id"):
            conn.execute(f"ALTER TABLE decisions DROP COLUMN {col}")
        conn.execute("DELETE FROM schema_migrations WHERE migration_id = '0047_assistant_records_writes'")
        conn.commit()

    info = initialize_database()
    assert info.schema_current.migration_id == CURRENT_SCHEMA_MIGRATION_ID
    with open_sqlite_connection() as conn:
        reapplied = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE migration_id = '0047_assistant_records_writes'"
        ).fetchone()
    assert reapplied is not None
    decs = list_decisions("w-legacy")
    assert len(decs) == 1
    assert decs[0].id == "d-legacy"
    assert decs[0].title == "Legacy Decision"
    assert decs[0].ledger_state is None
    assert decs[0].ledger_reason is None
    assert decs[0].reopen_condition is None
    assert decs[0].superseded_by_decision_id is None
