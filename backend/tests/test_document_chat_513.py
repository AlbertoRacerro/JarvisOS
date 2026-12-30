"""Private document turns use the ordinary chat broker without normal chat privileges."""
from __future__ import annotations

import json
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.database import initialize_database
from app.modules.agents.hermes.document_chat import document_request, document_roots, relative_document_path
from app.modules.agents.hermes.supervisor import HermesSupervisor, dispatch_tool, own_grant_id
from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.ai.retrieval_owners import is_document_thread
from app.modules.ai.settings import ensure_ai_settings
from app.modules.ai.thread_models import AIThreadCreate, AIThreadSubmit
from app.modules.ai.thread_service import AIThreadError, create_thread, submit_interaction
from app.modules.workspaces.service import seed_default_workspace


def test_private_configuration_and_paths(monkeypatch, tmp_path: Path):
    for value in ("", "[]", "broken", '{"pc":"/"}', '{"pc":"/mnt/c"}', '{"pc":"../escape"}'):
        monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", value)
        assert not document_roots()
        assert not document_request("File locali")
    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({"design": str(tmp_path)}))
    assert document_request("File locali, dove sono le fonti?")
    assert document_request("Leggi la cartella Design")
    assert document_request("design/file.md")
    assert document_request(f"verify {tmp_path}/file.md")
    assert not document_request("Explain design choices.")
    roots = {"Plans": Path("/mnt/c/My Docs")}
    for path in (r"C:\My Docs\proof.md", "file:///c:/My%20Docs/proof.md", "plans/proof.md"):
        assert relative_document_path(path, roots) == "Plans/proof.md"
    assert relative_document_path("/mnt/c/My Docs2/proof.md", roots).startswith("/")


def test_document_thread_and_follow_up_are_read_only(monkeypatch, tmp_path: Path):
    initialize_database()
    workspace = seed_default_workspace()
    ensure_ai_settings()
    thread = create_thread(AIThreadCreate(workspace_id=workspace.id))
    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({"reports": str(tmp_path)}))
    titled = create_thread(AIThreadCreate(workspace_id=workspace.id, title="File locali, leggi reports/source.md"))
    assert is_document_thread(titled.id)
    (tmp_path / "source.md").write_text("Local result 127")
    worker = HermesSupervisor("unused", route_for_role=lambda _: "local:llamacpp")
    monkeypatch.setattr(worker, "start", lambda: None)
    monkeypatch.setattr(worker, "_send", lambda _: None)
    monkeypatch.setattr(worker, "_await", lambda *a, **k: {"type": "ack"})
    turns = []

    def observe(prompt, **kwargs):
        turns.append((kwargs, dict(worker.live_grants)))
        return {"status": "failed", "error": "end of test"}

    monkeypatch.setattr(worker, "turn", observe)
    pool = SimpleNamespace(for_thread=lambda _, private=False: worker, lock_for=lambda _: nullcontext(), schedule_idle_stop=lambda _: None)
    availability = [{"route_class": "hermes:agent", "availability": {"runtime_reachable": True},
                     "roles": [{"role_id": "isaac", "available": True}]}]
    for prompt in ("Leggi reports/source.md", "e poi?"):
        submit_interaction(workspace_id=workspace.id, thread_id=thread.id, app_state=SimpleNamespace(hermes_supervisor=pool),
                           route_availability=availability,
                           payload=AIThreadSubmit(request_id=str(uuid4()), prompt=prompt, route_class="hermes:agent"))
    assert is_document_thread(thread.id)
    assert worker.home.name == "hermes-documents"
    assert len(turns) == 2
    assert turns[0][1].keys().isdisjoint(turns[1][1])
    for turn, grants in turns:
        assert turn["allowed_tools"] == ["mcp__jarvis__jarvis_repo_read"]
        assert len(grants) == 1
        assert "reports" in turn["context_blocks"][0]["content"]
    grant_id, grant = next(iter(worker.live_grants.items()))
    now = datetime.now(UTC)
    call = StructuredToolCall(
        call_id="read", capability_id="jarvis.repo_read", grant_id=grant_id,
        correlation_id="read", session_ref=worker.session, arguments={"op": "read", "path": "reports/source.md"},
        requested_at=now, deadline_at=now + timedelta(seconds=30),
    )
    # A model that calls tools in its own format states no permission: only reading the documents is meant by that.
    for given, status in ((None, "succeeded"), ("other", "refused")):
        actual = own_grant_id(worker.live_grants, call.capability_id, given, worker.session, now=now)
        assert dispatch_tool(call.model_copy(update={"grant_id": actual}), live_grants=worker.live_grants).status == status
    assert own_grant_id(worker.live_grants, "jarvis.shell_exec", None, worker.session, now=now) == "none"
    read = dispatch_tool(call, live_grants=worker.live_grants)
    assert read.result and read.result["content"] == "Local result 127"
    for other in ("jarvis.consult", "jarvis.frontier_ask", "jarvis.take_back", "jarvis.web_search",
                  "jarvis.records_act", "jarvis.python", "jarvis.turn_plan"):
        forged = call.model_copy(update={"capability_id": other, "grant_id": "session-turn"})
        assert dispatch_tool(forged, live_grants=worker.live_grants).status == "refused"
    local = call.model_copy(update={"arguments": {**call.arguments, "scope": "local"}})
    for constraints in ({"is_local": True, "route_class": "local:llamacpp"},
                        {"local_documents": True, "is_local": True, "route_class": "external:cloud"},
                        {"local_documents": True, "is_local": False, "route_class": "local:llamacpp"},
                        {"local_documents": True, "is_local": True, "route_class": "fake"}):
        altered = grant.model_copy(update={"constraints": constraints})
        assert dispatch_tool(local, live_grants={grant_id: altered}).status == "refused"
    worker.live_grants.clear()
    worker.active_interaction_id = "ordinary"
    worker.hears_notes = True
    assert not worker.add_note("Leggi reports/source.md")
    assert not worker.waiting_notes
    worker.live_grants[grant_id] = grant
    monkeypatch.delenv("JARVISOS_DOCUMENT_ROOTS")
    assert dispatch_tool(call, live_grants=worker.live_grants).status == "refused"
    with pytest.raises(AIThreadError, match="chat Jarvis"):
        submit_interaction(workspace_id=workspace.id, thread_id=thread.id,
                           payload=AIThreadSubmit(request_id="other", prompt="Send this", route_class="external:cloud"))
