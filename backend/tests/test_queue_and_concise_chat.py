"""Tests for editable supervisor queue (Blocco A) and concise, scoped Qwen4 chat checks (Blocco B)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.agents.hermes.document_chat import document_request
from app.modules.agents.hermes.document_counts import DocumentCounts, comparison_check
from app.modules.agents.hermes.local_documents import read_documents
from app.modules.agents.hermes.queue_tool import dispatch_queue_act_tool, dispatch_queue_read_tool
from app.modules.agents.hermes.verification import verify_answer
from app.modules.agents.hermes.ways import needs_number_check
from app.modules.ai.agent_contracts import AgentSessionRef, CapabilityGrantRef, CapabilityScope, StructuredToolCall
from app.modules.workspace_actions import service as wa_service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest
from tests.queue_support import seed_interaction

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "commitments.py"
NOW = "2026-12-27T01:00:00Z"


def _load_commitments() -> Any:
    spec = importlib.util.spec_from_file_location("commitments", _SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def control_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Path]:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    control = tmp_path / "control"
    control.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("JARVIS_CONTROL_DIR", str(control))
    monkeypatch.setenv("JARVISOS_LIVE_DIRECTIVES_ENABLED", "1")
    initialize_database()
    with open_sqlite_connection() as conn:
        conn.execute(
            "INSERT INTO workspaces (id, name, slug, description, created_at, updated_at) "
            "VALUES ('ws1', 'Workspace 1', 'ws1', 'Queue test workspace', ?, ?)",
            (NOW, NOW),
        )
        conn.commit()
    from app.modules.ai.models import AISettingsUpdate
    from app.modules.ai.settings import ensure_ai_settings, update_ai_settings
    ensure_ai_settings()
    update_ai_settings(AISettingsUpdate(provider_mode="local_llamacpp"))
    cm = _load_commitments()
    return cm, control


def _seed_tasks(cm: Any, control: Path) -> list[str]:
    e1, _ = cm.add_requirement(control, kind="task", lane="B", text="Fix CFD boundary mesh validation and export", origins=["test"])
    e2, _ = cm.add_requirement(control, kind="task", lane="B", text="Improve chat voice latency on local Qwen4", origins=["test"])
    e3, _ = cm.add_requirement(control, kind="task", lane="C", text="Add DWSIM heat exchanger preset template", origins=["test"])
    return [e1["id"], e2["id"], e3["id"]]


# --- Blocco A: commitments.py queue operations -----------------------------------------------------------------------
def test_pause_resume_and_next_item_skip_paused(control_env: tuple[Any, Path]) -> None:
    cm, control = control_env
    t1, t2, _t3 = _seed_tasks(cm, control)

    cm.set_queue_state(control, t1, queue_state="paused", reason="Aspetta verifica utente")
    active, _ = cm.list_queue(control, include_paused=False)
    all_items, _ = cm.list_queue(control, include_paused=True)
    assert [it["id"] for it in active if it["lane"] == "B"] == [t2]
    assert [it["id"] for it in all_items if it["lane"] == "B"] == [t1, t2]

    cm.set_queue_state(control, t1, queue_state="active", reason="Sbloccato")
    active_after, _ = cm.list_queue(control, lane="B", include_paused=False)
    assert [it["id"] for it in active_after] == [t1, t2]


def test_partial_done_splits_atomically_in_place(control_env: tuple[Any, Path]) -> None:
    cm, control = control_env
    t1, t2, _t3 = _seed_tasks(cm, control)

    res, _ = cm.partial_done(
        control,
        t1,
        completed_text="Fix CFD boundary mesh validation",
        remaining_text="Export CFD boundary mesh report to PDF",
        pr=901,
        test_ref="backend/tests/test_queue_and_concise_chat.py::test_partial_done_splits_atomically_in_place",
        guard="backend/tests/test_commitments_ops.py",
        gh=lambda _args: {
            "state": "MERGED",
            "title": f"Partial completion for {t1}",
            "body": f"Covers {t1}",
            "headRefName": "feat/partial",
            "mergedAt": NOW,
            "mergeCommit": {"oid": "a" * 40},
        },
    )
    state, warnings = cm.load_state(control)
    assert warnings == []
    reqs = state["requirements"]
    assert reqs[t1]["status"] == "superseded"
    assert reqs[t1]["superseded_by"] == res["remaining_id"]
    assert reqs[res["done_id"]]["status"] == "done"
    assert reqs[res["remaining_id"]]["status"] == "open"
    assert reqs[res["remaining_id"]]["lane"] == "B"
    # Remainder keeps the exact original position before t2
    active_b = [it["id"] for it in cm.list_queue(control, lane="B")[0]]
    assert active_b == [res["remaining_id"], t2]


def test_export_live_markdown_renders_active_and_paused(control_env: tuple[Any, Path], tmp_path: Path) -> None:
    cm, control = control_env
    t1, t2, _t3 = _seed_tasks(cm, control)
    cm.set_queue_state(control, t2, queue_state="paused", reason="HOLD")
    out = tmp_path / "DA_FARE_LIVE.md"
    counts = cm.export_live_markdown(control, out)
    text = out.read_text(encoding="utf-8")
    assert counts["active"] == 2 and counts["paused"] == 1
    assert t1 in text and t2 in text and "HOLD" in text


# --- Blocco A: workspace_actions queue tiering (immediate + Undo vs 1-click confirm) ---------------------------------
@pytest.mark.parametrize("action", [
    {"op": "queue_move", "lane": "A", "first": True, "reason": "Priorità utente"},
    {"op": "queue_set_state", "queue_state": "paused"},
])
@pytest.mark.parametrize("invalid", [
    {"origin_kind": None}, {"verbatim_sha256": "0" * 64}, {"verbatim_bytes": 1},
])
def test_immediate_queue_rejects_unverified_interaction(control_env, action, invalid):
    cm, control = control_env
    task, *_ = _seed_tasks(cm, control)
    seed_interaction(**invalid)
    before = cm.load_state(control)
    request = ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current", "actions": [{**action, "req_id": task}],
    })
    origin = ActionOrigin(kind="local", thread_id="th-1", interaction_id="int-1", model="local-agent")
    result = wa_service.submit("ws1", request, origin)
    assert result.state == "refused" and result.reason_code == "unverified_provenance"
    assert wa_service.submit("ws1", request, origin).action_id == result.action_id
    assert cm.load_state(control) == before


@pytest.mark.parametrize("op", ["queue_add", "queue_close"])
@pytest.mark.parametrize("change", ["missing", "replacement", "origin", "legacy"])
def test_confirmation_requires_original_interaction(control_env, op, change):
    cm, control = control_env
    task, *_ = _seed_tasks(cm, control)
    action = (
        {"op": op, "lane": "B", "text": "Inspect the pump"}
        if op == "queue_add" else {"op": op, "req_id": task, "mode": "supersede", "reason": "Obsolete"}
    )
    request = ActionRequest.model_validate({"surface": "queue", "base_revision": "current", "actions": [action]})
    origin = ActionOrigin(kind="local", thread_id="th-1", interaction_id="int-1")
    before = cm.load_state(control)
    refused = wa_service.submit("ws1", request, origin)
    assert refused.reason_code == "unverified_provenance"
    assert wa_service.submit("ws1", request, origin).action_id == refused.action_id
    seed_interaction()
    proposal = wa_service.submit("ws1", request, origin)
    assert (proposal.state, proposal.tier) == ("proposed", "confirm")
    assert wa_service.submit("ws1", request, origin).action_id == proposal.action_id
    with open_sqlite_connection() as conn:
        if change == "missing":
            conn.execute("DELETE FROM ai_thread_interactions WHERE id='int-1'")
        elif change == "replacement":
            raw = b"Different message"
            conn.execute(
                "UPDATE ai_thread_interactions SET user_text=?, verbatim_sha256=?, verbatim_bytes=? WHERE id='int-1'",
                (raw.decode(), hashlib.sha256(raw).hexdigest(), len(raw)),
            )
        elif change == "origin":
            conn.execute("UPDATE ai_thread_interactions SET origin_kind=NULL WHERE id='int-1'")
        else:
            conn.execute("UPDATE workspace_actions SET undo_snapshot_json=NULL WHERE id=?", (proposal.action_id,))
        conn.commit()
    if change in ("missing", "origin"):
        retry = wa_service.submit("ws1", request, origin)
        assert retry.reason_code == "unverified_provenance"
        assert wa_service.submit("ws1", request, origin).action_id == retry.action_id
    result = wa_service.apply("ws1", proposal.action_id)
    assert (result.state, result.reason_code) == ("refused", "unverified_provenance")
    assert cm.load_state(control) == before


def test_queue_move_and_pause_are_immediate_with_undo(control_env: tuple[Any, Path]) -> None:
    cm, control = control_env
    t1, t2, _t3 = _seed_tasks(cm, control)
    seed_interaction(thread_id="th1", interaction_id="in1", user_text="Move the second task first and pause the first.")
    origin = ActionOrigin(kind="local", thread_id="th1", interaction_id="in1", model="local-agent")

    req = ActionRequest.model_validate({
        "surface": "queue",
        "base_revision": "current",
        "actions": [
            {"op": "queue_move", "req_id": t2, "lane": "A", "first": True, "reason": "Priorita utente"},
            {"op": "queue_set_state", "req_id": t1, "queue_state": "paused", "reason": "In pausa"},
        ],
    })
    outcome = wa_service.submit("ws1", req, origin)
    assert wa_service.submit("ws1", req, origin).action_id == outcome.action_id
    wrong_thread = origin.model_copy(update={"thread_id": "other"})
    assert wa_service.submit("ws1", req, wrong_thread).reason_code == "unverified_provenance"
    with open_sqlite_connection() as conn:
        conn.execute("UPDATE ai_thread_interactions SET verbatim_bytes=0 WHERE id='in1'")
        conn.commit()
    refused = wa_service.submit("ws1", req, origin)
    assert refused.reason_code == "unverified_provenance"
    assert wa_service.submit("ws1", req, origin).action_id == refused.action_id
    assert outcome.state == "applied"
    assert outcome.tier == "immediate"
    assert outcome.undo_available is True

    state, _ = cm.load_state(control)
    assert state["requirements"][t2]["lane"] == "A"
    assert state["requirements"][t1]["queue_state"] == "paused"

    undone = wa_service.undo("ws1", outcome.action_id)
    assert undone.state == "undone"
    state_after, _ = cm.load_state(control)
    assert state_after["requirements"][t2]["lane"] == "B"
    assert state_after["requirements"][t1]["queue_state"] == "active"


def test_queue_add_and_close_require_confirmation_and_warn_duplicates(
    control_env: tuple[Any, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cm, control = control_env
    t1, _t2, _t3 = _seed_tasks(cm, control)
    seed_interaction(thread_id="th1", interaction_id="in2")
    origin = ActionOrigin(kind="local", thread_id="th1", interaction_id="in2", model="local-agent")
    from app.modules.workspace_actions import queue_actions

    orig_batch = cm.apply_queue_batch
    monkeypatch.setattr(
        cm,
        "apply_queue_batch",
        lambda *args, **kwargs: orig_batch(
            *args,
            gh=lambda _a: {
                "state": "MERGED",
                "title": f"Partial completion for {t1}",
                "body": f"Covers {t1}",
                "headRefName": "feat/partial",
                "mergedAt": NOW,
                "mergeCommit": {"oid": "b" * 40},
            },
            **kwargs,
        ),
    )
    monkeypatch.setattr(queue_actions, "_load_commitments", lambda: cm)

    # Propose adding a near-duplicate task
    add_req = ActionRequest.model_validate({
        "surface": "queue",
        "base_revision": "current",
        "actions": [{
            "op": "queue_add",
            "kind": "task",
            "lane": "B",
            "text": "Fix CFD boundary mesh validation checks",
            "first": True,
        }],
    })
    proposed = wa_service.submit("ws1", add_req, origin)
    assert proposed.state == "proposed"
    assert proposed.tier == "confirm"
    assert proposed.reason and t1 in proposed.reason

    # Nothing written to events.jsonl before Apply
    before_apply, _ = cm.load_state(control)
    assert len(before_apply["requirements"]) == 3

    applied = wa_service.apply("ws1", proposed.action_id)
    assert applied.state == "applied"
    assert applied.undo_available is True
    after_apply, _ = cm.load_state(control)
    assert len(after_apply["requirements"]) == 4

    # Propose partial_done close on t1 WITHOUT proof -> refused (spec 525 removes proof-less closures)
    no_proof_req = ActionRequest.model_validate({
        "surface": "queue",
        "base_revision": "current",
        "actions": [{
            "op": "queue_close",
            "req_id": t1,
            "mode": "partial_done",
            "reason": "No proof supplied",
            "completed_text": "Boundary mesh validation",
            "remaining_text": "Boundary mesh export",
        }],
    })
    refused_close = wa_service.submit("ws1", no_proof_req, origin)
    assert refused_close.state == "refused" and refused_close.reason_code == "proof_required"

    # Confirm-tier queue_close with proof stays proposed until explicit Apply (never auto-applied)
    close_req = ActionRequest.model_validate({
        "surface": "queue",
        "base_revision": "current",
        "actions": [{
            "op": "queue_close",
            "req_id": t1,
            "mode": "partial_done",
            "reason": "PR #902",
            "completed_text": "Boundary mesh validation",
            "remaining_text": "Boundary mesh export",
            "pr": 902,
            "test_ref": "backend/tests/test_queue_and_concise_chat.py::test_partial_done_splits_atomically_in_place",
            "guard": "backend/tests/test_commitments_ops.py",
        }],
    })
    close_prop = wa_service.submit("ws1", close_req, origin)
    assert close_prop.state == "proposed" and close_prop.tier == "confirm"
    assert cm.load_state(control)[0]["requirements"][t1]["status"] == "open"

    applied_close = wa_service.apply("ws1", close_prop.action_id)
    assert applied_close.state == "applied" and applied_close.undo_available is True
    after_close, _ = cm.load_state(control)
    assert after_close["requirements"][t1]["status"] == "superseded"

    # Undo restores original t1 ID/status without minting a new ID or side-effect archive rule.
    assert wa_service.undo("ws1", applied_close.action_id).state == "undone"
    restored_reqs = cm.load_state(control)[0]["requirements"]
    assert restored_reqs[t1]["status"] == "open"
    assert restored_reqs[t1]["superseded_by"] is None
    assert not any(r["kind"] == "rule" and "Archivio" in r["text"] for r in restored_reqs.values())
    texts = [r["text"] for r in restored_reqs.values()
             if r["kind"] == "task" and r["status"] not in {"superseded", "done"}]
    assert after_close["requirements"][t1]["text"] in texts and "Boundary mesh export" not in texts


def test_queue_guards_local_only_mixed_tier_and_secrets(control_env: tuple[Any, Path]) -> None:
    cm, control = control_env
    t1, _t2, _t3 = _seed_tasks(cm, control)
    local_origin = ActionOrigin(kind="local", thread_id="th1", interaction_id="in3", model="local-agent")
    relay_origin = ActionOrigin(kind="relay", thread_id="th1", relay_run_id="r1")

    # Relay/cloud origin refused
    relay_out = wa_service.submit("ws1", ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current",
        "actions": [{"op": "queue_set_state", "req_id": t1, "queue_state": "paused"}],
    }), relay_origin)
    assert relay_out.state == "refused" and relay_out.reason_code == "local_only"

    # Mixed immediate + confirm refused
    mixed_out = wa_service.submit("ws1", ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current",
        "actions": [
            {"op": "queue_set_state", "req_id": t1, "queue_state": "paused"},
            {"op": "queue_add", "lane": "B", "text": "New directive"},
        ],
    }), local_origin)
    assert mixed_out.state == "refused" and mixed_out.reason_code == "mixed_queue_tier"

    # Secret detected refused & redacted
    secret_out = wa_service.submit("ws1", ActionRequest.model_validate({
        "surface": "queue", "base_revision": "current",
        "actions": [{"op": "queue_add", "lane": "B", "text": "Use key sk-1234567890abcdef1234567890abcdef"}],
    }), local_origin)
    assert secret_out.state == "refused" and secret_out.reason_code == "secret_detected"
    assert "sk-123456" not in json.dumps(secret_out.request)

    # Hermes broker tools enforce local route
    now = datetime.now(UTC)
    cloud_grant = CapabilityGrantRef(
        grant_id="g1", capability_id="jarvis.queue_read", issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id="ws1"),
        constraints={"route_class": "openrouter:foo", "is_local": False},
        issued_at=now, expires_at=now + timedelta(minutes=5),
    )
    local_grant = CapabilityGrantRef(
        grant_id="g2", capability_id="jarvis.queue_read", issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id="ws1"),
        constraints={"route_class": "local:qwen", "is_local": True},
        issued_at=now, expires_at=now + timedelta(minutes=5),
    )
    call = StructuredToolCall(
        call_id="c1",
        capability_id="jarvis.queue_read",
        grant_id="g2",
        correlation_id="corr-1",
        requested_at=now,
        deadline_at=now + timedelta(minutes=1),
        arguments={"limit": 10},
    )
    assert dispatch_queue_read_tool(call, "ws1", "err", grant=cloud_grant) == (None, "capability_denied")
    res, _ = dispatch_queue_read_tool(call, "ws1", "err", grant=local_grant)
    assert res and res["counts"]["active_open"] == 3 and len(res["items"]) == 3

    act_grant = CapabilityGrantRef(
        grant_id="g3", capability_id="jarvis.queue_act", issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id="ws1"),
        constraints={"route_class": "local:qwen", "is_local": True},
        issued_at=now, expires_at=now + timedelta(minutes=5),
    )
    act_call = StructuredToolCall(
        call_id="c2",
        capability_id="jarvis.queue_act",
        grant_id="g3",
        correlation_id="corr-2",
        requested_at=now,
        deadline_at=now + timedelta(minutes=1),
        arguments={"actions": [{"op": "queue_set_state", "req_id": t1, "queue_state": "paused"}]},
    )
    refused, _ = dispatch_queue_act_tool(act_call, "ws1", "err", grant=act_grant, interaction_id="in-act-1")
    assert refused and refused["reason_code"] == "unverified_provenance"
    seed_interaction(thread_id="th1", interaction_id="in-act-1", user_text="Pause the first task.")
    act_call = act_call.model_copy(update={"session_ref": AgentSessionRef(
        jarvis_thread_id="th1", hermes_session_id="session", profile_id="profile",
        workspace_id="ws1", generation=1, upstream_revision="test",
    )})
    act_res, _ = dispatch_queue_act_tool(act_call, "ws1", "err", grant=act_grant, interaction_id="in-act-1")
    assert act_res and act_res["applied"] is True and act_res["undo_available"] is True


def test_document_request_does_not_trap_queue_edit_prompts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({"work": str(tmp_path)}))
    for edit_prompt in (
        "Metti in cima alla coda del supervisor il task CFD",
        "Metti in pausa la direttiva req-123 nella coda",
        "Aggiungi una nuova direttiva alla coda: testa il voice chat",
        "Riordina le priorità della coda del supervisor",
    ):
        assert not document_request(edit_prompt), edit_prompt
    # Pure status read still routes normally
    assert document_request("Quali direttive restano aperte?")


# --- Blocco B: verification.py Italian units, scoped needs_number_check, comparison_check ----------------------------
def test_italian_prose_numbers_do_not_trigger_false_unit_warnings() -> None:
    prose = (
        "Hai 12 mesi di finestra di priorità e contratti di 20 anni con il Politecnico. "
        "Servono 3 giorni per la PEC, 5 linee di dosaggio, 2 nodi principali e 1 scheda riassuntiva."
    )
    verdict = verify_answer(prose, [])
    assert verdict["status"] == "passed" and verdict["warning_count"] == 0

    bad_unit = verify_answer("La portata vale 10 kg/bogus e la temperatura -5 K.", [])
    kinds = {c["kind"] for c in bad_unit["checks"]}
    assert "unit" in kinds and "physical_bounds" in kinds


def test_needs_number_check_scoped_to_engineering_and_science() -> None:
    for non_tech in (
        "Dimmi cosa dobbiamo fare ora che abbiamo l'NDA fatto da Jacobacci",
        "Aggiorna l'Allegato E e prepara la PEC prima del TTO",
        "Quali direttive restano aperte nella coda del supervisor?",
        "Metti in pausa la direttiva sulle alghe",
    ):
        assert not needs_number_check(non_tech, []), non_tech

    for tech in (
        "Che pompa serve per 4 L/min a 2 bar?",
        "Stimiamo la perdita di carico nel tubo da 40 mm",
        "Facciamo brainstorming sul meccanismo di pulizia magnetica",
        "Quanto costa il serbatoio in HDPE e qual è il CAPEX?",
        "Imposta la simulazione CFD del reattore",
    ):
        assert needs_number_check(tech, []), tech

    assert not needs_number_check("Metti in cima alla coda il task CFD", ["supervisor_queue"])
    assert not needs_number_check("Calcola la potenza della pompa", ["calculate"])
    assert needs_number_check("Parliamone", ["brainstorm"])


def test_comparison_check_only_fires_when_user_asked_to_compare_counts(tmp_path: Path) -> None:
    (tmp_path / "a.jsonl").write_text('{"id":"1"}\n{"id":"2"}')
    (tmp_path / "b.md").write_text("| ID | note |\n| --- | --- |\n| 2 | x |\n| 3 | y |\n")
    counts = DocumentCounts()
    first, _ = read_documents({"w": tmp_path}, {"path": "w/a.jsonl", "op": "read"}, counts=counts)
    second, _ = read_documents({"w": tmp_path}, {"path": "w/b.md", "op": "read"}, counts=counts)
    assert first and second

    # Non-comparison question: silent!
    assert comparison_check("Ho letto 2 documenti e propongo 3 passi.", [first, second],
                            question="Dimmi cosa dobbiamo fare ora che abbiamo l'NDA") is None
    # Explicit comparison question omitting intersection -> triggers concise check
    assert comparison_check("Ci sono 2 file con 2 voci ciascuno.", [first, second],
                            question="Confronta i conteggi e l'intersezione tra i due file") is not None
