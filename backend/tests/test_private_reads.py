"""What was read on this computer does not leave by a search, a page address or a cloud turn."""
from __future__ import annotations

import json
import time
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


def test_an_address_that_tells_the_project_stays_closed_after_private_reads(
    ref: AgentSessionRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.modules.consult.outgoing_query.tells_something_private", lambda text, _workspace: "45 mm" if "45" in text else "")
    plain, _ = _call(ref, "jarvis.browser_page_read", {"url": "https://www.example.org/en/products/diaphragm-pumps/"})
    made_up, grant = _call(ref, "jarvis.browser_page_read", {"url": "https://example.org/find?q=tube+45+mm"})
    assert private_reads.address_refusal(made_up) is None  # nothing private to carry away
    _read(ref, "private")
    assert private_reads.address_refusal(plain) is None  # a page known by heart opens
    refused = dispatch_tool(made_up, live_grants={"grant": grant}, browser_page_runner=lambda *_a, **_k: pytest.fail("opened"))
    assert refused.result is not None and refused.result["reason_code"] == "address_not_given"
    search, search_grant = _call(ref, "jarvis.web_search", {"query": "x"})
    private_reads.note_result(search, search_grant, ref.workspace_id, {
        "searched_as": "https://example.org/find?q=tube+45+mm", "removed": "https://example.org/find?q=tube+45+mm", "results": []})
    assert private_reads.address_refusal(made_up) is not None  # its own query approves nothing
    private_reads.note_result(search, search_grant, ref.workspace_id, {"results": [{"url": "https://example.org/find?q=tube+45+mm"}]})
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


def test_addresses_are_recognised_as_people_and_sites_write_them(ref: AgentSessionRef, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.modules.consult.outgoing_query.tells_something_private", lambda *_a: "words")
    _read(ref, "private")
    search, grant = _call(ref, "jarvis.web_search", {"query": "x"})
    page = "https://en.wikipedia.org/wiki/Pump_(disambiguation)"
    private_reads.note_result(search, grant, ref.workspace_id, {"results": [{"url": page}]})
    assert private_reads.address_refusal(_call(ref, "jarvis.browser_page_read", {"url": page})[0]) is None
    monkeypatch.setattr(private_reads, "_user_words", lambda _thread: "guarda example.org/listino (e basta).")
    assert private_reads.address_refusal(_call(ref, "jarvis.browser_page_read", {"url": "https://example.org/listino"})[0]) is None
    assert private_reads.address_refusal(_call(ref, "jarvis.browser_page_read", {"url": "https://example.org/listino?q=altro"})[0]) is not None


def test_an_article_found_by_its_number_opens_at_any_of_its_addresses(ref: AgentSessionRef, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.modules.consult.outgoing_query.tells_something_private", lambda *_a: "words")
    _read(ref, "private")
    search, grant = _call(ref, "jarvis.paper_search", {"query": "x"})
    private_reads.note_result(search, grant, ref.workspace_id, {"papers": [
        {"doi": "10.1186/s40643-018-0214-8"}, {"url": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC6477735/"}]})

    def opens(url: str) -> bool:
        return private_reads.address_refusal(_call(ref, "jarvis.browser_page_read", {"url": url})[0]) is None

    assert opens("https://doi.org/10.1186/s40643-018-0214-8") and opens("https://dx.doi.org/10.1186/S40643-018-0214-8")
    assert opens("https://www.ebi.ac.uk/europepmc/webservices/rest/PMC6477735/fullTextXML")
    assert opens("https://pmc.ncbi.nlm.nih.gov/articles/PMC6477735/")
    for made_up in ("https://doi.org/10.1186/what-i-read?45+mm", "https://pmc.ncbi.nlm.nih.gov/articles/PMC6477735/?q=what-i-read",
                    "https://example.org/tube-45-mm"):
        assert not opens(made_up), made_up


def test_a_memory_search_that_found_nothing_read_nothing(ref: AgentSessionRef) -> None:
    call, grant = _call(ref, "jarvis.memory_read", {"op": "search", "query": "x"})
    private_reads.note_result(call, grant, ref.workspace_id, {"op": "search", "query": "x", "matches": []})
    assert not private_reads.has_private_reads("thread")
    private_reads.note_result(call, grant, ref.workspace_id, {"op": "search", "query": "x", "matches": [{"line": "text"}]})
    assert private_reads.has_private_reads("thread")


def test_the_passage_that_matters_is_found_deep_in_a_long_file(ref: AgentSessionRef) -> None:
    _read(ref, "filler words " * 2_000 + "the membrane is made of zirconia" + " more filler" * 2_000)
    text = private_reads.recent_private_text(ref.workspace_id, "zirconia membrane price")
    assert "membrane is made of zirconia" in text and len(text) <= private_reads.MAX_PRIVATE_CHARS


def test_only_commands_that_ran_mark_the_conversation(ref: AgentSessionRef) -> None:
    call, grant = _call(ref, "jarvis.shell_exec", {"command": "git push"})
    private_reads.note_result(call, grant, ref.workspace_id, {"executed": False, "summary": "waits"})
    assert not private_reads.has_private_reads("thread")
    private_reads.note_result(call, grant, ref.workspace_id, {"executed": True, "stdout": "text"})
    assert private_reads.has_private_reads("thread")


def test_a_conversation_that_read_files_neither_goes_on_outside_nor_is_indexed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.core.database import open_sqlite_connection
    from app.modules.ai import retrieval_owners
    from app.modules.ai.settings import ensure_ai_settings
    from app.modules.ai.thread_models import AIThreadCreate, AIThreadSubmit
    from app.modules.ai.thread_service import AIThreadError, create_thread, submit_interaction
    from app.modules.workspaces.service import seed_default_workspace

    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    workspace = seed_default_workspace()
    ensure_ai_settings()
    thread = create_thread(AIThreadCreate(workspace_id=workspace.id))
    private_reads._mark(workspace.id, thread.id)
    with pytest.raises(AIThreadError, match="nuova chat"):
        submit_interaction(workspace_id=workspace.id, thread_id=thread.id,
                           payload=AIThreadSubmit(request_id="one", prompt="Go on", route_class="local:fake"))
    assert not retrieval_owners.is_document_thread(thread.id)  # it keeps the ordinary tools
    with open_sqlite_connection(read_only=True) as connection:
        kept_out = [row[0] for row in connection.execute(retrieval_owners._DOCUMENT_THREADS)]
    assert thread.id in kept_out


def test_a_large_folder_is_read_to_the_end_aside(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from app.modules.agents.hermes import pc_index

    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    root = tmp_path / "files"
    root.mkdir()
    for number in range(6):
        (root / f"note{number}.md").write_text("x", encoding="utf-8")
    assert pc_index.refresh_index({"Files": root}, force=True, max_entries=2)["unfinished"] == 1
    deadline = time.monotonic() + 20
    while pc_index._finishing and time.monotonic() < deadline:
        time.sleep(0.02)
    assert pc_index.refresh_index({"Files": root})["total_indexed"] == 6


def test_two_edits_of_one_file_both_stay(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ref: AgentSessionRef) -> None:
    from app.modules.workspace_actions import service
    from app.modules.workspace_actions.models import ActionOrigin, ActionRequest

    folder = tmp_path / "docs"
    folder.mkdir()
    note = folder / "register.md"
    note.write_text("# Version 1\n\n| a |\n", encoding="utf-8")
    monkeypatch.setenv("JARVISOS_PC_ACCESS_ENABLED", "1")
    monkeypatch.setenv("JARVISOS_PC_EXTRA_ROOTS", "{}")
    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({"Docs": str(folder)}))
    edits = [{"op": "file_patch", "path": "Docs/register.md", "old_text": "Version 1", "new_text": "Version 2"},
             {"op": "file_patch", "path": "Docs/register.md", "old_text": "| a |", "new_text": "| a |\n| b |"}]
    origin = ActionOrigin(kind="local", thread_id="thread", interaction_id="i", model="local-agent")
    outcome = service.submit(ref.workspace_id, ActionRequest.model_validate({
        "surface": "local_files", "base_revision": "current", "actions": edits}), origin)
    assert outcome.state == "applied" and len(outcome.changes) == 1
    assert note.read_text(encoding="utf-8") == "# Version 2\n\n| a |\n| b |\n"
    service.undo(ref.workspace_id, outcome.action_id)
    assert note.read_text(encoding="utf-8") == "# Version 1\n\n| a |\n"


def test_a_document_chat_searches_through_the_check_and_opens_only_given_pages(
    ref: AgentSessionRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.agents.hermes import supervisor

    monkeypatch.setenv("JARVISOS_PC_ACCESS_ENABLED", "1")
    documents = _call(ref, "jarvis.repo_read", {"op": "read"})[1]
    documents = documents.model_copy(update={"grant_id": "docs", "constraints": {
        "local_documents": True, "is_local": True, "route_class": "local:llamacpp"}})
    page, grant = _call(ref, "jarvis.browser_page_read", {"url": "https://example.org/find?q=words+from+a+file"})
    grants = {"docs": documents, page.grant_id: grant}
    monkeypatch.setattr("app.modules.consult.outgoing_query.tells_something_private", lambda *_a: "words")
    private_reads._mark(ref.workspace_id, ref.jarvis_thread_id)
    opened: list[object] = []
    result = supervisor.dispatch_tool(page, live_grants=grants, browser_page_runner=lambda *a, **k: opened.append(a))
    assert not opened and (result.result or {}).get("reason_code") == "address_not_given"
    advice = page.model_copy(update={"capability_id": "jarvis.frontier_ask"})
    assert supervisor.dispatch_tool(advice, live_grants=grants).status == "refused"
