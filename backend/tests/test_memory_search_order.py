"""What a question finds: by its words that matter, once per record, records before old chats, open questions too."""

from __future__ import annotations

import json

import pytest

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.ai import retrieval_index
from app.modules.ai.retrieval_query import WORKSPACE_SCOPED_OWNERS, query_context
from app.modules.engineering.guided_flow import create_question
from app.modules.modeling.models import DecisionCreate
from app.modules.modeling.service import create_decision
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace

OWNERS = tuple(sorted(WORKSPACE_SCOPED_OWNERS))


@pytest.fixture()
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    return create_workspace(WorkspaceCreate(name="Pontoon", slug="pontoon")).id


def found(project, query, limit=9):
    result = query_context(query, workspace_id=project, source_scope=OWNERS, limit=limit, token_budget=12_000)
    return [(item["source_ref"]["object_type"], item["source_ref"]["object_id"]) for item in result["evidence"]]


def test_a_record_takes_one_place_whatever_the_ending_of_the_word(project):
    decision = create_decision(project, DecisionCreate(title="Tubi", decision_text="Tubi in PMMA."))
    for number in range(4):
        create_decision(project, DecisionCreate(title=f"Voce {number}", decision_text="Che cosa sono e di che tipo."))
    places = found(project, "di che plastica sono i tubi?")
    assert places[0] == ("decision", decision.id)
    assert len(places) == len(set(places))
    assert found(project, "un tubo")[0] == ("decision", decision.id)


def test_an_open_question_is_found_and_read(project):
    with open_sqlite_connection() as connection:
        question = create_question(connection, project, "Bastano le onde per mescolare?", what_changes="La pompa")
        connection.commit()
    assert ("design_question", question["id"]) in found(project, "onde e pompa")


def test_meaning_is_compared_on_what_the_record_says():
    record = {"created_at": "2026-12-24T21:05:06", "decision_text": 'PMMA "cast".', "id": "a88f", "value": 5.0}
    text = "decision: Tubi\n" + json.dumps(record)
    assert retrieval_index.plain_words(text) == 'decision: Tubi\nPMMA "cast".\n5.0'
    assert retrieval_index.plain_words("A page.\nSecond line.") == "A page.\nSecond line."


def test_a_question_of_small_words_only_still_searches():
    assert retrieval_index._any_word(["che", "cosa"]) == '"che" OR "cos"*'
    assert retrieval_index._any_word(["di", "tubi", "PMMA"]) == '"tub"* OR "PMMA"'
