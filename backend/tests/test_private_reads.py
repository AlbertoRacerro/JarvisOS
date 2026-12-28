"""What was read on this computer does not leave by a search, a page address or a cloud turn."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.database import initialize_database
from app.modules.agents.hermes import private_reads
from app.modules.agents.hermes.supervisor import dispatch_tool
from app.modules.ai.agent_contracts import AgentSessionRef, CapabilityGrantRef, CapabilityScope, StructuredToolCall
from app.modules.consult.outgoing_query import prepare_outgoing_query
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace


@pytest.fixture
def ref(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AgentSessionRef:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    private_reads._passages.clear()
    private_reads._addresses.clear()
    ws = create_workspace(WorkspaceCreate(name="Reads", slug="reads"))
    return AgentSessionRef(workspace_id=ws.id, jarvis_thread_id="thread", hermes_session_id="session", profile_id="default",
                           generation=1, upstream_revision="r")


def _call(ref: AgentSessionRef, capability: str, arguments: dict[str, object]) -> tuple[StructuredToolCall, CapabilityGrantRef]:
    now = datetime.now(UTC)
    grant = CapabilityGrantRef(
        grant_id="grant", capability_id=capability, issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id=ref.workspace_id, jarvis_thread_id=ref.jarvis_thread_id),
        constraints={"route_class": "local:test", "is_local": True}, issued_at=now, expires_at=now + timedelta(minutes=5))
    call = StructuredToolCall(call_id="call", capability_id=capability, grant_id="grant", correlation_id="call",
                              session_ref=ref, arguments=arguments, requested_at=now, deadline_at=now + timedelta(minutes=5))
    return call, grant


def _read(ref: AgentSessionRef, text: str) -> None:
    call, grant = _call(ref, "jarvis.repo_read", {"op": "read", "scope": "local", "path": "Notes/pump.md"})
    private_reads.note_result(call, grant, ref.workspace_id, {"content": text})


def test_public_repository_reads_are_not_private(ref: AgentSessionRef) -> None:
    call, grant = _call(ref, "jarvis.repo_read", {"op": "read", "scope": "public", "path": "README.md"})
    private_reads.note_result(call, grant, ref.workspace_id, {"content": "public"})
    assert not private_reads.has_private_reads("thread")
    assert private_reads.recent_private_text(ref.workspace_id) == ""


def test_a_search_is_prepared_beside_what_was_read(ref: AgentSessionRef) -> None:
    prompts: list[str] = []

    def runner(**kwargs: object) -> SimpleNamespace:
        prompts.append(str(kwargs["user_prompt"]))
        return SimpleNamespace(response=SimpleNamespace(text=json.dumps(
            {"changes": [{"cut": "helical insert", "put": "internal element"}]})))

    prepare_outgoing_query("helical insert price", ref.workspace_id, runner=runner)
    assert "45 degrees" not in prompts.pop()
    _read(ref, "Our secret is the helical insert at 45 degrees")
    prepared = prepare_outgoing_query("helical insert price", ref.workspace_id, runner=runner)
    assert "helical insert at 45" in prompts[0]
    assert prepared.text is not None and "helical" not in prepared.text


def test_only_given_addresses_open_after_private_reads(ref: AgentSessionRef) -> None:
    made_up, grant = _call(ref, "jarvis.browser_page_read", {"url": "https://example.org/what-i-read"})
    assert private_reads.address_refusal(made_up) is None  # nothing private to carry away
    _read(ref, "private")
    refused = dispatch_tool(made_up, live_grants={"grant": grant}, browser_page_runner=lambda *_a, **_k: pytest.fail("opened"))
    assert refused.result is not None and refused.result["reason_code"] == "address_not_given"
    search, search_grant = _call(ref, "jarvis.web_search", {"query": "x"})
    private_reads.note_result(search, search_grant, ref.workspace_id, {"results": [{"url": "https://example.org/what-i-read/"}]})
    assert private_reads.address_refusal(made_up) is None


def test_the_conversation_stays_marked(ref: AgentSessionRef) -> None:
    _read(ref, "private")
    _read(ref, "again")
    assert private_reads.has_private_reads("thread")
    assert not private_reads.has_private_reads("another")


def test_a_cut_scan_keeps_known_files_and_finishes_aside(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.modules.agents.hermes import pc_index

    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    root = tmp_path / "files"
    root.mkdir()
    for number in range(6):
        (root / f"note{number}.md").write_text("x", encoding="utf-8")
    assert pc_index.refresh_index({"Files": root}, force=True)["total_indexed"] == 6
    asked: list[str] = []
    monkeypatch.setattr(pc_index, "_finish_in_background", lambda alias, _root: asked.append(alias))
    cut = pc_index.refresh_index({"Files": root}, force=True, max_entries=2)
    assert cut["total_indexed"] == 6 and asked == ["Files"]
