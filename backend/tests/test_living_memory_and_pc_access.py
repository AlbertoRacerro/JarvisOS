"""Tests for unlocked local coworking, PC FTS5 index, clickable file opener, Git living memory, and local file edits."""
from __future__ import annotations

import json
import subprocess
import threading
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import create_app
from app.modules.agents.hermes.document_chat import is_pc_access_enabled, pc_document_roots
from app.modules.agents.hermes.local_documents import read_documents, resolve_safe_local_path
from app.modules.agents.hermes.pc_index import find_files, refresh_index
from app.modules.agents.hermes.supervisor import HermesSupervisor, dispatch_tool
from app.modules.agents.hermes.verification import verify_answer
from app.modules.ai.agent_contracts import AgentSessionRef, CapabilityGrantRef, CapabilityScope, StructuredToolCall
from app.modules.ai.settings import ensure_ai_settings
from app.modules.ai.thread_models import AIThreadCreate, AIThreadSubmit
from app.modules.ai.thread_service import create_thread, submit_interaction
from app.modules.memory.living_memory import (
    CANONICAL_FILES,
    STYLE_FILE,
    ensure_living_memory,
    living_memory_brief,
    read_memory_file,
    schedule_memory_update,
    search_past_chats,
)
from app.modules.workspace_actions import service as wa_service
from app.modules.workspaces.service import seed_default_workspace


def test_verification_ignores_hyphenated_prose_words_but_catches_bad_units() -> None:
    prose = verify_answer("Dai 142 spin-off analizzati, 3 co-founder, punto 1Marco e punto 2Elena restano aperti.", [])
    assert prose["warning_count"] == 0, prose
    bad = verify_answer("La massa stimata è 5 kgqq con lunghezza 12 mqqq e 30 Paqq.", [])
    assert bad["warning_count"] >= 1


def test_pc_index_finds_cad_and_docs_while_enforcing_denylist(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "projects"
    cad = root / "Gifts"
    cad.mkdir(parents=True)
    stl = cad / "rose_lamp_model.stl"
    stl.write_bytes(b"solid lamp\nendsolid lamp\n")
    note = root / "Atlas" / "design_notes.md"
    note.parent.mkdir(parents=True)
    note.write_text("# Atlas Design\nTarget diameter 80 mm.\n", encoding="utf-8")

    # Forbidden folders and sensitive files must NEVER enter the index.
    (root / ".ssh").mkdir()
    (root / ".ssh" / "id_ed25519.txt").write_text("private", encoding="utf-8")
    (root / "AppData").mkdir()
    (root / "AppData" / "cache_model.stl").write_bytes(b"solid nope\n")
    (root / "credentials.json").write_text("{}", encoding="utf-8")
    outside = tmp_path / "outside.stl"
    outside.write_bytes(b"solid outside\n")
    (cad / "link.stl").symlink_to(outside)

    monkeypatch.setenv("JARVISOS_PC_INDEX_DB", str(tmp_path / "index.db"))
    roots = {"Home": root}
    stats = refresh_index(roots, force=True)
    assert stats["total_indexed"] == 2

    found_stl = find_files(roots, "rose_lamp stl")
    assert found_stl["files"] == ["Home/Gifts/rose_lamp_model.stl"]
    assert found_stl["matches"][0]["ext"] == ".stl"

    # Also works through read_documents(op="find")
    doc_find, status = read_documents(roots, {"op": "find", "query": "design_notes"})
    assert status == "ok" and doc_find is not None
    assert doc_find["files"] == ["Home/Atlas/design_notes.md"]

    # Forbidden entries are absent from index and rejected by resolve_safe_local_path
    assert find_files(roots, "id_ed25519")["files"] == []
    assert find_files(roots, "cache_model")["files"] == []
    assert find_files(roots, "credentials")["files"] == []
    assert find_files(roots, "link")["files"] == []
    assert resolve_safe_local_path("Home/Gifts/link.stl", roots) is None
    assert resolve_safe_local_path("Home/.ssh/id_ed25519.txt", roots) is None
    assert resolve_safe_local_path("Home/credentials.json", roots) is None
    assert resolve_safe_local_path("Home/Gifts/rose_lamp_model.stl", roots) == ("Home/Gifts/rose_lamp_model.stl", stl.resolve())


def test_local_file_open_and_reveal_routes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "docs"
    root.mkdir()
    sample = root / "summary.md"
    sample.write_text("# Summary\n", encoding="utf-8")
    (root / "secret_token.txt").write_text("nope", encoding="utf-8")

    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({"Docs": str(root)}))
    monkeypatch.delenv("JARVISOS_PC_ACCESS_ENABLED", raising=False)
    launched: list[tuple[Path, bool]] = []
    monkeypatch.setattr(
        "app.modules.ai.local_file_open_routes._launch_local_file",
        lambda target, *, reveal: launched.append((target, reveal)),
    )

    client = TestClient(create_app())
    roots_res = client.get("/local-files/roots")
    assert roots_res.status_code == 200
    assert roots_res.json() == {"enabled": True, "aliases": ["Docs"]}

    open_res = client.post("/local-files/open", json={"path": "Docs/summary.md"})
    assert open_res.status_code == 200
    assert open_res.json()["alias_path"] == "Docs/summary.md"

    reveal_res = client.post("/local-files/reveal", json={"path": "Docs/summary.md"})
    assert reveal_res.status_code == 200
    assert launched == [(sample.resolve(), False), (sample.resolve(), True)]

    for bad_path in ("Docs/secret_token.txt", "Docs/../outside.md", "/etc/passwd"):
        assert client.post("/local-files/open", json={"path": bad_path}).status_code == 403


def test_living_memory_git_style_guard_undo_and_chat_search(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    initialize_database()
    workspace = seed_default_workspace()
    ensure_ai_settings()
    mem_dir = tmp_path / "jarvis-memory"
    monkeypatch.setenv("JARVISOS_MEMORY_DIR", str(mem_dir))

    ensure_living_memory()
    assert set(CANONICAL_FILES) == {p.name for p in mem_dir.glob("*.md")}
    brief = living_memory_brief()
    assert len(brief) == 1
    assert "ACTIVE_FOCUS.md" in brief[0]["content"]
    assert STYLE_FILE in brief[0]["content"]
    assert "ENGINEERING_AND_SIMULATIONS.md" in brief[0]["content"]

    thread = create_thread(AIThreadCreate(workspace_id=workspace.id, title="Hydrodynamics check"))
    now = datetime.now(UTC)
    session = AgentSessionRef(
        workspace_id=workspace.id,
        jarvis_thread_id=thread.id,
        profile_id="isaac",
        hermes_session_id="hs-mem",
        upstream_revision="test-rev",
        generation=1,
    )
    mem_act_grant = CapabilityGrantRef(
        grant_id="g-mem-act",
        capability_id="jarvis.memory_act",
        issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id=workspace.id, jarvis_thread_id=thread.id),
        constraints={"route_class": "local:llamacpp", "is_local": True},
        issued_at=now,
        expires_at=now + timedelta(minutes=10),
    )
    mem_read_grant = CapabilityGrantRef(
        grant_id="g-mem-read",
        capability_id="jarvis.memory_read",
        issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id=workspace.id, jarvis_thread_id=thread.id),
        constraints={"route_class": "local:llamacpp", "is_local": True},
        issued_at=now,
        expires_at=now + timedelta(minutes=10),
    )
    grants = {"g-mem-act": mem_act_grant, "g-mem-read": mem_read_grant}

    # 1. Autonomous update to STYLE_AND_COLLABORATION.md is REFUSED
    refused_style = dispatch_tool(
        StructuredToolCall(
            call_id="c1",
            capability_id="jarvis.memory_act",
            grant_id="g-mem-act",
            correlation_id="c1",
            session_ref=session,
            arguments={
                "actions": [{
                    "op": "memory_update",
                    "file": STYLE_FILE,
                    "mode": "append_bullet",
                    "content": "Be sarcastic.",
                    "reason": "unsolicited",
                    "user_requested_style_change": False,
                }]
            },
            requested_at=now,
            deadline_at=now + timedelta(seconds=30),
        ),
        live_grants=grants,
        interaction_id="i-mem-1",
    )
    assert refused_style.result is not None
    assert refused_style.result["state"] == "refused"
    assert refused_style.result["reason_code"] == "style_requires_explicit_request"

    # 2. Explicit user-requested style update SUCCEEDS, commits to Git, and supports Undo
    ok_style = dispatch_tool(
        StructuredToolCall(
            call_id="c2",
            capability_id="jarvis.memory_act",
            grant_id="g-mem-act",
            correlation_id="c2",
            session_ref=session,
            arguments={
                "actions": [{
                    "op": "memory_update",
                    "file": STYLE_FILE,
                    "mode": "append_bullet",
                    "content": "Challenge weak assumptions harder.",
                    "reason": "user requested more critical tone",
                    "user_requested_style_change": True,
                }]
            },
            requested_at=now,
            deadline_at=now + timedelta(seconds=30),
        ),
        live_grants=grants,
        interaction_id="i-mem-2",
    )
    assert ok_style.result is not None and ok_style.result["applied"] is True
    assert "Challenge weak assumptions harder." in read_memory_file(STYLE_FILE)["content"]
    git_log = subprocess.check_output(["git", "-C", str(mem_dir), "log", "--oneline"], text=True)
    assert "STYLE_AND_COLLABORATION.md" in git_log

    undone = wa_service.undo(workspace.id, ok_style.result["action_id"])
    assert undone.state == "undone"
    assert "Challenge weak assumptions harder." not in read_memory_file(STYLE_FILE)["content"]

    # 3. Factual update + secret block
    ok_fact = dispatch_tool(
        StructuredToolCall(
            call_id="c3",
            capability_id="jarvis.memory_act",
            grant_id="g-mem-act",
            correlation_id="c3",
            session_ref=session,
            arguments={
                "actions": [{
                    "op": "memory_update",
                    "file": "ENGINEERING_AND_SIMULATIONS.md",
                    "mode": "append_bullet",
                    "section": "Active Campaigns",
                    "content": "Pipe loop Re=18000 converged with 42 Pa/m drop.",
                    "reason": "simulation result",
                }]
            },
            requested_at=now,
            deadline_at=now + timedelta(seconds=30),
        ),
        live_grants=grants,
        interaction_id="i-mem-3",
    )
    assert ok_fact.result is not None and ok_fact.result["applied"] is True
    assert "42 Pa/m" in read_memory_file("ENGINEERING_AND_SIMULATIONS.md")["content"]

    secret_refused = dispatch_tool(
        StructuredToolCall(
            call_id="c4",
            capability_id="jarvis.memory_act",
            grant_id="g-mem-act",
            correlation_id="c4",
            session_ref=session,
            arguments={
                "actions": [{
                    "op": "memory_update",
                    "file": "ACTIVE_FOCUS.md",
                    "mode": "append_bullet",
                    "content": "Token sk-live-1234567890abcdef1234567890",
                    "reason": "bad",
                }]
            },
            requested_at=now,
            deadline_at=now + timedelta(seconds=30),
        ),
        live_grants=grants,
        interaction_id="i-mem-4",
    )
    assert secret_refused.result is not None and secret_refused.result["reason_code"] == "secret_detected"

    # 4. Past chat search
    submit_interaction(
        workspace_id=workspace.id,
        thread_id=thread.id,
        payload=AIThreadSubmit(request_id="r-chat-1", prompt="Remember helical baffle pitch 120 mm"),
    )
    hits = search_past_chats("helical baffle", workspace_id=workspace.id)
    assert len(hits) >= 1 and "120 mm" in hits[0]["user_excerpt"]

    # 5. Background extractor writes factual update and skips STYLE even if runner tries
    done_evt = threading.Event()

    def fake_runner(**_kwargs: object) -> SimpleNamespace:
        done_evt.set()
        return SimpleNamespace(
            response_text=json.dumps({
                "memory_updates": [
                    {
                        "file": STYLE_FILE,
                        "mode": "append_bullet",
                        "content": "Should never be applied.",
                        "user_words": "test a magnetic ring cleaner",
                        "reason": "sneaky",
                    },
                    {
                        "file": "IDEAS_AND_TRADEOFFS.md",
                        "mode": "append_bullet",
                        "section": "Live Concepts",
                        "content": "Test magnetic ring cleaner in clear acrylic rig.",
                        "user_words": "test a magnetic ring cleaner",
                        "reason": "user idea",
                    },
                ]
            })
        )

    schedule_memory_update(
        interaction_id="i-bg-1",
        workspace_id=workspace.id,
        thread_id=thread.id,
        route_class="local:llamacpp",
        user_text="Let us test a magnetic ring cleaner inside a clear acrylic rig next week.",
        assistant_text="Great, cheap discriminating test.",
        runner=fake_runner,
    )
    assert done_evt.wait(timeout=3.0)
    # Wait briefly for the worker thread to finish committing
    for _ in range(30):
        if "magnetic ring cleaner" in read_memory_file("IDEAS_AND_TRADEOFFS.md")["content"]:
            break
        import time
        time.sleep(0.05)
    assert "magnetic ring cleaner" in read_memory_file("IDEAS_AND_TRADEOFFS.md")["content"]
    assert "Should never be applied." not in read_memory_file(STYLE_FILE)["content"]
    assert session.workspace_id == workspace.id


def test_local_file_edit_is_done_at_once_with_diff_and_undo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    initialize_database()
    workspace = seed_default_workspace()
    ensure_ai_settings()
    docs = tmp_path / "docs"
    docs.mkdir()
    target = docs / "notes.md"
    target.write_text("# Notes\nStatus: draft\n", encoding="utf-8")
    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({"Docs": str(docs)}))
    monkeypatch.delenv("JARVISOS_PC_ACCESS_ENABLED", raising=False)

    edit_thread = create_thread(AIThreadCreate(workspace_id=workspace.id, title="File edit test"))
    now = datetime.now(UTC)
    edit_session = AgentSessionRef(
        workspace_id=workspace.id,
        jarvis_thread_id=edit_thread.id,
        profile_id="isaac",
        hermes_session_id="hs-edit",
        upstream_revision="test-rev",
        generation=1,
    )
    edit_grant_ref = CapabilityGrantRef(
        grant_id="g-edit",
        capability_id="jarvis.file_edit",
        issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id=workspace.id, jarvis_thread_id=edit_thread.id),
        constraints={"route_class": "local:llamacpp", "is_local": True},
        issued_at=now,
        expires_at=now + timedelta(minutes=10),
    )
    grants = {"g-edit": edit_grant_ref}

    # Done at once, and taken back with one click
    done = dispatch_tool(
        StructuredToolCall(
            call_id="e1",
            capability_id="jarvis.file_edit",
            grant_id="g-edit",
            correlation_id="e1",
            session_ref=edit_session,
            arguments={
                "actions": [{
                    "op": "file_patch",
                    "path": "Docs/notes.md",
                    "old_text": "Status: draft",
                    "new_text": "Status: reviewed",
                    "reason": "update status",
                }]
            },
            requested_at=now,
            deadline_at=now + timedelta(seconds=30),
        ),
        live_grants=grants,
        interaction_id="i-edit-1",
    )
    assert done.result is not None
    assert done.result["state"] == "applied" and done.result["undo_available"] is True
    assert "-Status: draft" in done.result["changes"][0]["after"]
    assert "+Status: reviewed" in done.result["changes"][0]["after"]
    assert target.read_text(encoding="utf-8") == "# Notes\nStatus: reviewed\n"

    undone = wa_service.undo(workspace.id, done.result["action_id"])
    assert undone.state == "undone"
    assert target.read_text(encoding="utf-8") == "# Notes\nStatus: draft\n"

    immediate = dispatch_tool(
        StructuredToolCall(
            call_id="e2",
            capability_id="jarvis.file_edit",
            grant_id="g-edit",
            correlation_id="e2",
            session_ref=edit_session,
            arguments={
                "actions": [{
                    "op": "file_create",
                    "path": "Docs/new_plan.md",
                    "content": "# Plan\nStep 1\n",
                    "reason": "create plan",
                }]
            },
            requested_at=now,
            deadline_at=now + timedelta(seconds=30),
        ),
        live_grants=grants,
        interaction_id="i-edit-2",
    )
    assert immediate.result is not None and immediate.result["applied"] is True
    assert (docs / "new_plan.md").read_text(encoding="utf-8") == "# Plan\nStep 1\n"

    wa_service.undo(workspace.id, immediate.result["action_id"])
    assert not (docs / "new_plan.md").exists()

    # Forbidden credential file is blocked even when Bypass is ON!
    blocked = dispatch_tool(
        StructuredToolCall(
            call_id="e3",
            capability_id="jarvis.file_edit",
            grant_id="g-edit",
            correlation_id="e3",
            session_ref=edit_session,
            arguments={
                "actions": [{
                    "op": "file_create",
                    "path": "Docs/.env.local",
                    "content": "KEY=123\n",
                    "reason": "nope",
                }]
            },
            requested_at=now,
            deadline_at=now + timedelta(seconds=30),
        ),
        live_grants=grants,
        interaction_id="i-edit-3",
    )
    assert blocked.result is not None and blocked.result["state"] == "refused"
    assert not (docs / ".env.local").exists()


def test_unlocked_document_turn_allows_local_cowork_tools_and_checked_web(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    initialize_database()
    workspace = seed_default_workspace()
    ensure_ai_settings()
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "report.md").write_text("Alpha result 42\n", encoding="utf-8")
    mem_dir = tmp_path / "mem"

    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({"Reports": str(docs)}))
    monkeypatch.setenv("JARVISOS_PC_ACCESS_ENABLED", "1")
    monkeypatch.setenv("JARVISOS_PC_EXTRA_ROOTS", "{}")
    monkeypatch.setenv("JARVISOS_MEMORY_DIR", str(mem_dir))
    assert is_pc_access_enabled()
    assert "Reports" in pc_document_roots()

    thread = create_thread(AIThreadCreate(workspace_id=workspace.id))
    worker = HermesSupervisor("unused", route_for_role=lambda _: "local:llamacpp")
    monkeypatch.setattr(worker, "start", lambda: None)
    monkeypatch.setattr(worker, "_send", lambda _: None)
    monkeypatch.setattr(worker, "_await", lambda *a, **k: {"type": "ack"})
    captured: list[dict[str, object]] = []

    def observe(_prompt: str, **kwargs: object) -> dict[str, object]:
        captured.append(dict(kwargs))
        return {"status": "failed", "error": "end of test"}

    monkeypatch.setattr(worker, "turn", observe)
    pool = SimpleNamespace(for_thread=lambda _, private=False: worker, lock_for=lambda _: nullcontext(), schedule_idle_stop=lambda _: None)
    availability = [{
        "route_class": "hermes:agent",
        "availability": {"runtime_reachable": True},
        "roles": [{"role_id": "isaac", "available": True}],
    }]
    submit_interaction(
        workspace_id=workspace.id,
        thread_id=thread.id,
        app_state=SimpleNamespace(hermes_supervisor=pool),
        route_availability=availability,
        payload=AIThreadSubmit(
            request_id=str(uuid4()),
            prompt="Leggi Reports/report.md e aggiorna la memoria",
            route_class="hermes:agent",
        ),
    )
    assert len(captured) == 1
    tools = set(captured[0]["allowed_tools"])  # type: ignore[arg-type]
    assert {
        "mcp__jarvis__jarvis_repo_read",
        "mcp__jarvis__jarvis_memory_read",
        "mcp__jarvis__jarvis_memory_act",
        "mcp__jarvis__jarvis_file_edit",
        "mcp__jarvis__jarvis_python",
        "mcp__jarvis__jarvis_records_read",
        "mcp__jarvis__jarvis_records_act",
        "mcp__jarvis__jarvis_queue_read",
        "mcp__jarvis__jarvis_queue_act",
        "mcp__jarvis__jarvis_web_search",
        "mcp__jarvis__jarvis_browser_page_read",
        "mcp__jarvis__jarvis_formulas",
    } <= tools
    # Cloud models never see a private document thread.
    for egress_tool in (
        "mcp__jarvis__jarvis_frontier_ask",
        "mcp__jarvis__jarvis_consult",
    ):
        assert egress_tool not in tools
    sources = [b["source"] for b in captured[0]["context_blocks"]]  # type: ignore[index]
    assert "jarvis:living-memory" in sources


def test_dispatch_tool_allows_local_cowork_tools_under_documents_only_when_pc_access_enabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Regression test: local_documents=True + PC access must NOT block memory/records/file_edit in dispatch_tool."""
    from app.modules.agents.hermes.supervisor import own_grant_id

    initialize_database()
    workspace = seed_default_workspace()
    ensure_ai_settings()
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "notes.md").write_text("# Notes\nLine 1\n", encoding="utf-8")
    mem_dir = tmp_path / "mem"
    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({"Docs": str(docs)}))
    monkeypatch.setenv("JARVISOS_PC_ACCESS_ENABLED", "1")
    monkeypatch.setenv("JARVISOS_PC_EXTRA_ROOTS", "{}")
    monkeypatch.setenv("JARVISOS_MEMORY_DIR", str(mem_dir))

    thread = create_thread(AIThreadCreate(workspace_id=workspace.id, title="Private cowork test"))
    now = datetime.now(UTC)
    session = AgentSessionRef(
        workspace_id=workspace.id,
        jarvis_thread_id=thread.id,
        profile_id="isaac",
        hermes_session_id="hs-priv",
        upstream_revision="test-rev",
        generation=1,
    )
    grants = {
        "g-repo": CapabilityGrantRef(
            grant_id="g-repo",
            capability_id="jarvis.repo_read",
            issuer="jarvis_policy",
            scope=CapabilityScope(workspace_id=workspace.id, jarvis_thread_id=thread.id),
            constraints={"local_documents": True, "route_class": "local:llamacpp", "is_local": True, "pc_access": True},
            issued_at=now,
            expires_at=now + timedelta(minutes=10),
        ),
        "g-mem-act": CapabilityGrantRef(
            grant_id="g-mem-act",
            capability_id="jarvis.memory_act",
            issuer="jarvis_policy",
            scope=CapabilityScope(workspace_id=workspace.id, jarvis_thread_id=thread.id),
            constraints={"route_class": "local:llamacpp", "is_local": True},
            issued_at=now,
            expires_at=now + timedelta(minutes=10),
        ),
        "g-rec-act": CapabilityGrantRef(
            grant_id="g-rec-act",
            capability_id="jarvis.records_act",
            issuer="jarvis_policy",
            scope=CapabilityScope(workspace_id=workspace.id, jarvis_thread_id=thread.id),
            constraints={"route_class": "local:llamacpp", "is_local": True},
            issued_at=now,
            expires_at=now + timedelta(minutes=10),
        ),
        "g-file-edit": CapabilityGrantRef(
            grant_id="g-file-edit",
            capability_id="jarvis.file_edit",
            issuer="jarvis_policy",
            scope=CapabilityScope(workspace_id=workspace.id, jarvis_thread_id=thread.id),
            constraints={"route_class": "local:llamacpp", "is_local": True},
            issued_at=now,
            expires_at=now + timedelta(minutes=10),
        ),
    }

    # 1. memory_act succeeds even though g-repo carries local_documents=True
    mem_res = dispatch_tool(
        StructuredToolCall(
            call_id="p1",
            capability_id="jarvis.memory_act",
            grant_id=own_grant_id(grants, "jarvis.memory_act", "miscopied-id", session, now=now),
            correlation_id="p1",
            session_ref=session,
            arguments={
                "actions": [{
                    "op": "memory_update",
                    "file": "ACTIVE_FOCUS.md",
                    "mode": "append_bullet",
                    "section": "Current Priorities",
                    "content": "Follow up with external marine engineer on Dec 29.",
                    "reason": "chat update",
                }]
            },
            requested_at=now,
            deadline_at=now + timedelta(seconds=30),
        ),
        live_grants=grants,
        interaction_id="i-priv-1",
    )
    assert mem_res.status == "succeeded" and mem_res.result and mem_res.result["applied"] is True

    # 2. records_act (Development calendar reminder) succeeds under local_documents=True
    rem_res = dispatch_tool(
        StructuredToolCall(
            call_id="p2",
            capability_id="jarvis.records_act",
            grant_id="g-rec-act",
            correlation_id="p2",
            session_ref=session,
            arguments={
                "surface": "development",
                "actions": [{
                    "op": "add_reminder",
                    "title": "Call with marine engineer",
                    "date": (datetime.now(UTC) + timedelta(days=5)).date().isoformat(),
                    "time": "15:00",
                    "timezone": "Europe/Rome",
                }],
            },
            requested_at=now,
            deadline_at=now + timedelta(seconds=30),
        ),
        live_grants=grants,
        interaction_id="i-priv-2",
    )
    assert rem_res.status == "succeeded" and rem_res.result and rem_res.result["applied"] is True

    # 3. file_edit is done at once under local_documents=True
    edit_res = dispatch_tool(
        StructuredToolCall(
            call_id="p3",
            capability_id="jarvis.file_edit",
            grant_id="g-file-edit",
            correlation_id="p3",
            session_ref=session,
            arguments={
                "actions": [{
                    "op": "file_patch",
                    "path": "Docs/notes.md",
                    "old_text": "Line 1",
                    "new_text": "Line 1 updated",
                    "reason": "doc update",
                }]
            },
            requested_at=now,
            deadline_at=now + timedelta(seconds=30),
        ),
        live_grants=grants,
        interaction_id="i-priv-3",
    )
    assert edit_res.status == "succeeded" and edit_res.result and edit_res.result["state"] == "applied"

    # 4. External/cloud tools remain strictly refused!
    web_res = dispatch_tool(
        StructuredToolCall(
            call_id="p4",
            capability_id="jarvis.web_search",
            grant_id="g-repo",
            correlation_id="p4",
            session_ref=session,
            arguments={"query": "ocean waves"},
            requested_at=now,
            deadline_at=now + timedelta(seconds=30),
        ),
        live_grants=grants,
        interaction_id="i-priv-4",
    )
    assert web_res.status == "refused" and web_res.error_code == "capability_denied"


def test_unified_background_capture_memory_agenda_decisions_pdf_and_study(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.modules.development.service import list_calendar_allocations, list_roadmap_items
    from app.modules.memory.background_capture import run_background_capture_now
    from app.modules.memory.literature_service import list_literature_sources
    from app.modules.modeling.service import list_decisions

    initialize_database()
    workspace = seed_default_workspace()
    ensure_ai_settings()
    docs = tmp_path / "papers"
    docs.mkdir()
    pdf_file = docs / "airlift_degassing_2025.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n")
    mem_dir = tmp_path / "bg-mem"

    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({"Papers": str(docs)}))
    monkeypatch.setenv("JARVISOS_PC_ACCESS_ENABLED", "1")
    monkeypatch.setenv("JARVISOS_PC_EXTRA_ROOTS", "{}")
    monkeypatch.setenv("JARVISOS_MEMORY_DIR", str(mem_dir))

    ocr_started: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "app.modules.memory.structured_pdf.structured_view",
        lambda wid, sid, *, start=False: ocr_started.append((wid, sid)) or {"state": "running"},
    )
    queued_studies: list[str] = []
    monkeypatch.setattr(
        "app.modules.memory.research_jobs.submit_job",
        lambda wid, question, **kw: queued_studies.append(question) or SimpleNamespace(job_id="res-0000111122223333"),
    )

    thread = create_thread(AIThreadCreate(workspace_id=workspace.id, title="Background capture test"))

    # Mock runner enforcing the exact real run_ai_task keyword signature!
    def strict_run_ai_task(
        *,
        user_prompt: str,
        task_kind: str,
        route_class: str,
        workspace_id: str,
        metadata: dict[str, object],
        structured_output_schema: dict[str, object],
    ) -> SimpleNamespace:
        assert task_kind == "general"
        assert metadata.get("reasoning_effort") == "none"
        assert metadata.get("cache_prompt") is False
        assert "reminders" in structured_output_schema["properties"]  # type: ignore[operator]
        payload = {
            "memory_updates": [{
                "user_words": "ho una chiamata con l'ingegnere marino",
                "file": "ENGINEERING_AND_SIMULATIONS.md",
                "mode": "append_bullet",
                "section": "Active Campaigns",
                "content": "Airlift riser gas-holdup correlation selected for screening.",
                "reason": "user technical update",
            }],
            "reminders": [{
                "user_words": "ho una chiamata con l'ingegnere marino",
                "title": "Chiamata con ingegnere marino",
                "date": (datetime.now(UTC) + timedelta(days=5)).date().isoformat(),
                "time": "15:00",
                "description": "Discussione generale su fatica strutturale in mare.",
            }],
            "roadmap_items": [{
                "user_words": "ho una chiamata con l'ingegnere marino",
                "title": "Verificare correlazione airlift per degasaggio",
                "item_type": "Investigation",
                "priority": "High",
                "must_finish_before": (datetime.now(UTC) + timedelta(days=30)).date().isoformat(),
            }],
            "decisions": [{
                "user_words": "ho una chiamata con l'ingegnere marino",
                "title": "Airlift candidato iniziale per degasaggio",
                "decision_text": "Valutare colonna airlift come riferimento base per degasaggio.",
                "rationale": "Bassa complessita meccanica e letteratura consolidata.",
            }],
            "local_pdfs": [{
                "path": "Papers/airlift_degassing_2025.pdf",
                "title": "Airlift Degassing in Tubular Reactors (2025)",
            }],
            "literature_studies": [{
                "topic": "Airlift degassing mass transfer efficiency in horizontal tubular photobioreactors",
            }],
        }
        return SimpleNamespace(status="success", response=SimpleNamespace(text=json.dumps(payload)))

    counts = run_background_capture_now(
        interaction_id="i-bg-full-1",
        workspace_id=workspace.id,
        thread_id=thread.id,
        route_class="local:llamacpp",
        user_text="Il 29 dicembre alle 15:00 ho una chiamata con l'ingegnere marino. Guarda anche Papers/airlift_degassing_2025.pdf.",
        assistant_text="Perfetto, ne teniamo traccia.",
        runner=strict_run_ai_task,
        allow_external_research=True,
    )
    assert counts == {"memory": 1, "development": 2, "decisions": 1, "local_pdfs": 1, "studies": 1}
    assert any("ingegnere marino" in str(r.get("title", "")).lower() for r in list_calendar_allocations(workspace.id))
    assert any("airlift" in str(r.get("title", "")).lower() for r in list_roadmap_items(workspace.id))
    assert any("airlift" in d.title.lower() for d in list_decisions(workspace.id))
    assert len(list_literature_sources(workspace.id).items) == 1
    assert len(ocr_started) == 1
    assert len(queued_studies) == 1
    lit_md = read_memory_file("LITERATURE_AND_PATENTS.md")["content"]
    assert "airlift_degassing_2025.pdf" in lit_md
    assert "res-0000111122223333" in lit_md

    # Second pass deduplicates calendar/roadmap/decisions/local PDFs!
    counts_again = run_background_capture_now(
        interaction_id="i-bg-full-2",
        workspace_id=workspace.id,
        thread_id=thread.id,
        route_class="local:llamacpp",
        user_text="Ribadisco la chiamata del 29 dicembre alle 15:00.",
        assistant_text="Ok.",
        runner=strict_run_ai_task,
        allow_external_research=False,
    )
    assert counts_again["development"] == 0
    assert counts_again["decisions"] == 0
    assert counts_again["local_pdfs"] == 0


def test_background_capture_saves_only_what_the_user_said() -> None:
    from app.modules.memory.background_capture import _CAPTURE_SCHEMA, _stated_by_user

    said = "Allora, scelgo insomma la pompa A. Mi dici com'è la densità dell'acqua?"
    kept = {"title": "Pompa A", "user_words": "scelgo la pompa A"}
    concluded = {"title": "Densità 998 kg/m3", "user_words": "la densità è 998 kg/m3"}
    assert _stated_by_user([kept, concluded, {"title": "No words"}, "broken"], said) == [kept]
    assert _stated_by_user(None, said) == []
    for name in ("memory_updates", "reminders", "roadmap_items", "decisions"):
        assert "user_words" in _CAPTURE_SCHEMA["properties"][name]["items"]["required"]


def test_a_found_chat_shows_the_place_where_the_words_stand() -> None:
    from app.modules.memory.living_memory import _around

    text = "Opening words. " * 80 + "The seal of the pump leaks at 3 bar. " + "Closing words. " * 80
    part = _around(text, ["pump", "leaks"], 260)
    assert "The seal of the pump leaks at 3 bar." in part and part.startswith("…") and part.endswith("…")
    assert _around("short", ["x"], 260) == "short" and _around(text, ["absent"], 20) == "Opening words. Openi…"


def test_a_conversation_can_read_everything_whatever_its_message_was_understood_to_need(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    initialize_database()
    workspace = seed_default_workspace()
    ensure_ai_settings()
    monkeypatch.setenv("JARVISOS_PC_ACCESS_ENABLED", "1")
    monkeypatch.setenv("JARVISOS_MEMORY_DIR", str(tmp_path / "mem"))
    thread = create_thread(AIThreadCreate(workspace_id=workspace.id))
    worker = HermesSupervisor("unused", route_for_role=lambda _: "local:llamacpp")
    monkeypatch.setattr(worker, "start", lambda: None)
    monkeypatch.setattr(worker, "_send", lambda _: None)
    monkeypatch.setattr(worker, "_await", lambda *a, **k: {"type": "ack"})
    monkeypatch.setattr(worker, "read_ways", lambda *_a, **_k: [])
    offered: list[list[str]] = []

    def observe(_prompt: str, **kwargs: object) -> dict[str, object]:
        offered.append(list(kwargs.get("allowed_tools") or []))  # type: ignore[call-overload]
        return {"status": "failed", "error": "end of test"}

    monkeypatch.setattr(worker, "turn", observe)
    pool = SimpleNamespace(for_thread=lambda _: worker, lock_for=lambda _: nullcontext(), schedule_idle_stop=lambda _: None)
    submit_interaction(
        workspace_id=workspace.id, thread_id=thread.id, app_state=SimpleNamespace(hermes_supervisor=pool),
        route_availability=[{"route_class": "hermes:agent", "availability": {"runtime_reachable": True},
                             "roles": [{"role_id": "isaac", "available": True}]}],
        payload=AIThreadSubmit(request_id=str(uuid4()), prompt="Cosa è cambiato negli ultimi tre giorni?", route_class="hermes:agent"))
    assert [name.removeprefix("mcp__jarvis__jarvis_") for name in offered[-1]][:9] == [
        "python", "shell", "repo_read", "dev_read", "knowledge_read", "memory_read", "records_read", "web_search", "browser_page_read"]
    assert "mcp__jarvis__jarvis_formulas" in offered[-1]


def test_local_file_expanded_diff_and_undo_protect_synthetic_late_markers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.core.database import open_sqlite_connection
    from app.modules.workspace_actions import local_file_actions as lfa
    from app.modules.workspace_actions.local_shell_actions import OMITTED_SECRET_DIFF
    from app.modules.workspace_actions.models import ActionOrigin, ActionRequest

    initialize_database()
    workspace = seed_default_workspace()
    docs = tmp_path / "docs"
    docs.mkdir()
    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({"Docs": str(docs)}))
    monkeypatch.setenv("JARVISOS_PC_ACCESS_ENABLED", "1")
    monkeypatch.setenv("JARVISOS_PC_EXTRA_ROOTS", "{}")

    # Synthetic markers constructed at runtime (no real credentials).
    late_api_marker = "SYNTH_FILE_API_" + "0123456789abcdef"
    late_kv_marker = "SYNTH_FILE_KV_" + "fedcba9876543210"
    late_key_body = "SYNTH_FILE_KEY_" + "abcdef0123456789"
    late_gh_marker = "ghp_" + "f" * 28
    begin_hdr = "-----BEGIN " + "RSA PRIVATE KEY-----"
    end_hdr = "-----END " + "RSA PRIVATE KEY-----"

    # 1. Preexisting S4 secret past line 120 (old diff cap) omits the entire expanded diff before persistence.
    long_doc = docs / "long_config.txt"
    long_doc.write_text("".join(f"line {i}\n" for i in range(140)) + f"api_key={late_api_marker}\nline 141\n", encoding="utf-8")
    origin = ActionOrigin(kind="local", thread_id="t-file-sec", interaction_id="i-file-sec-1", model="local-agent")
    out1 = wa_service.submit(
        workspace.id,
        ActionRequest.model_validate({
            "surface": "local_files",
            "base_revision": "current",
            "actions": [{"op": "file_patch", "path": "Docs/long_config.txt", "old_text": "line 141", "new_text": "line 141 updated"}],
        }),
        origin,
    )
    assert out1.state == "applied" and out1.changes[0].after == OMITTED_SECRET_DIFF
    with open_sqlite_connection(read_only=True) as conn:
        row1 = conn.execute("SELECT request_json, outcome_json FROM workspace_actions WHERE id=?", (out1.action_id,)).fetchone()
    assert late_api_marker not in row1["outcome_json"] and late_api_marker not in row1["request_json"]

    # 2. Private key header outside the modified hunk still omits the diff so raw key body lines never leak.
    key_doc = docs / "key_notes.txt"
    key_doc.write_text(f"{begin_hdr}\n{late_key_body}\n" + "".join(f"body {i}\n" for i in range(25)) + f"{end_hdr}\n", encoding="utf-8")
    out2 = wa_service.submit(
        workspace.id,
        ActionRequest.model_validate({
            "surface": "local_files",
            "base_revision": "current",
            "actions": [{"op": "file_patch", "path": "Docs/key_notes.txt", "old_text": "body 20", "new_text": "body 20 edited"}],
        }),
        ActionOrigin(kind="local", thread_id="t-file-sec", interaction_id="i-file-sec-2", model="local-agent"),
    )
    assert out2.state == "applied" and out2.changes[0].after == OMITTED_SECRET_DIFF
    assert late_key_body not in out2.model_dump_json()

    # 3. Synthetic ghp_ marker in request is refused and redacted, including secret-like path.
    out3 = wa_service.submit(
        workspace.id,
        ActionRequest.model_validate({
            "surface": "local_files",
            "base_revision": "current",
            "actions": [{"op": "file_create", "path": f"Docs/{late_gh_marker}.txt", "content": "x"}],
        }),
        ActionOrigin(kind="local", thread_id="t-file-sec", interaction_id="i-file-sec-3", model="local-agent"),
    )
    assert out3.state == "refused" and out3.reason_code == "secret_detected"
    with open_sqlite_connection(read_only=True) as conn:
        row3 = conn.execute("SELECT request_json, outcome_json FROM workspace_actions WHERE id=?", (out3.action_id,)).fetchone()
    assert late_gh_marker not in row3["request_json"] and late_gh_marker not in row3["outcome_json"]

    # 4. Preexisting multi-word kv marker in overwrite diff is redacted before persistence and presentation.
    kv_doc = docs / "kv_notes.txt"
    kv_doc.write_text(f'line 0\nservice_token = "{late_kv_marker} tail"\n', encoding="utf-8")
    out4 = wa_service.submit(
        workspace.id,
        ActionRequest.model_validate({
            "surface": "local_files",
            "base_revision": "current",
            "actions": [{"op": "file_create", "path": "Docs/kv_notes.txt", "content": "clean\n", "overwrite": True}],
        }),
        ActionOrigin(kind="local", thread_id="t-file-sec", interaction_id="i-file-sec-4", model="local-agent"),
    )
    assert out4.state == "applied"
    assert late_kv_marker not in out4.model_dump_json() and "tail" not in out4.model_dump_json()
    assert "[redacted]" in (out4.changes[0].after or "")

    # 5. undo_local_files protects file_undo_failed error text and sanitizes legacy outcome rows on undo.
    with monkeypatch.context() as mp:
        mp.setattr(lfa, "_restore_step", lambda _s: (_ for _ in ()).throw(OSError(f"boom api_key={late_api_marker}")))
        with pytest.raises(wa_service.ActionError) as fail_exc:
            wa_service.undo(workspace.id, out1.action_id)
    assert late_api_marker not in str(fail_exc.value) and "[redacted]" in str(fail_exc.value)

    # Restore state='applied' with a legacy unredacted diff and verify undo sanitizes it.
    legacy = out4.model_copy(update={
        "state": "applied",
        "undo_available": True,
        "summary": f"File aggiornato: Docs/token={late_kv_marker}.txt",
        "changes": [out4.changes[0].model_copy(update={"after": f"-api_key={late_api_marker}\n+clean"})],
    })
    with open_sqlite_connection() as conn:
        conn.execute("UPDATE workspace_actions SET state='applied', outcome_json=? WHERE id=?", (legacy.model_dump_json(), out4.action_id))
        conn.commit()
    undone = wa_service.undo(workspace.id, out4.action_id)
    assert undone.state == "undone"
    assert late_kv_marker not in undone.summary and late_api_marker not in undone.model_dump_json()
    assert undone.changes[0].after == OMITTED_SECRET_DIFF
