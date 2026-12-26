"""Private document conversations stay in chat and out of shared workspace search."""
from app.core.database import initialize_database, open_retrieval_index_connection, open_sqlite_connection
from app.modules.ai.kept_answers import KeepAnswer, keep_answer
from app.modules.ai.retrieval_index import SQLiteIndexStore
from app.modules.ai.retrieval_owners import canonical_owner_documents, is_document_thread, owner_catch_up
from app.modules.ai.settings import ensure_ai_settings
from app.modules.ai.thread_models import AIThreadCreate, AIThreadSubmit
from app.modules.ai.thread_service import create_thread, submit_interaction
from app.modules.events.service import log_event
from app.modules.workspaces.service import seed_default_workspace


def test_private_thread_excluded_from_projection_and_resolution() -> None:
    initialize_database()
    workspace = seed_default_workspace()
    ensure_ai_settings()
    store = SQLiteIndexStore(documents=lambda: ())
    private = create_thread(AIThreadCreate(workspace_id=workspace.id, title="LocalCanaryTitle"))
    other = create_thread(AIThreadCreate(workspace_id=workspace.id, title="Ordinary conversation"))
    turn = submit_interaction(workspace_id=workspace.id, thread_id=private.id,
                              payload=AIThreadSubmit(request_id="first-message", prompt="LocalCanaryQuestion"))
    owner_catch_up(store)
    assert not is_document_thread(private.id)
    refs = [doc.source_ref for doc in canonical_owner_documents({"ai_threads"})
            if doc.source_ref.object_id in {private.id, turn.interaction.id}]
    assert len(refs) == 2
    assert all(store.resolve_authoritative(ref).state == "current" for ref in refs)

    with open_sqlite_connection() as db:
        log_event(db, event_type="chat.local_documents", target_type="ai_thread", target_id=private.id,
                  actor="jarvis", workspace_id=workspace.id)
        db.commit()

    assert is_document_thread(private.id)
    assert not is_document_thread(other.id)
    # A cached reference must fail even before the next refresh.
    assert all(store.resolve_authoritative(ref).state == "unavailable" for ref in refs)
    assert {doc.source_ref.object_id for doc in canonical_owner_documents({"ai_threads"})} == {other.id}
    assert owner_catch_up(store)["ai_threads"]["deleted"] == 2
    with open_retrieval_index_connection() as db:
        assert not db.execute("SELECT 1 FROM docs WHERE text LIKE '%LocalCanary%'").fetchone()
        assert db.execute("SELECT 1 FROM docs WHERE object_id=?", (other.id,)).fetchone()

    kept = keep_answer(workspace.id, private.id, turn.interaction.id, KeepAnswer(title="Decision", text="Approved excerpt"))
    assert kept.text == "Approved excerpt" and "LocalCanary" not in kept.source
