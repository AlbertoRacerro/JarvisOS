"""The model on this computer reads one line per record and says which ones answer."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core.database import initialize_database
from app.modules.ai import record_chooser
from app.modules.ai.retrieval_query import WORKSPACE_SCOPED_OWNERS, query_context
from app.modules.modeling.models import DecisionCreate
from app.modules.modeling.service import create_decision
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace

OWNERS = tuple(sorted(WORKSPACE_SCOPED_OWNERS))


@pytest.fixture()
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    name = create_workspace(WorkspaceCreate(name="Pontoon", slug="pontoon")).id
    made = [create_decision(name, DecisionCreate(title=title, decision_text=text)).id for title, text in (
        ("Snodo", "Il corpo a U che collega due condotti."), ("Pompa", "Airlift."), ("Colore", "Bianco."))]
    return SimpleNamespace(id=name, made=made)


def ask_replying(reply, seen=None):
    def ask(prompt):
        if seen is not None:
            seen.append(prompt)
        return SimpleNamespace(response=SimpleNamespace(text=reply(prompt) if callable(reply) else reply))
    return ask


def number_of(prompt, word):
    return next(line.split(".")[0] for line in prompt.splitlines() if word in line)


def found(project, ask, **more):
    result = query_context("il pezzo che unisce i tubi", workspace_id=project.id, source_scope=OWNERS, limit=3,
                           token_budget=12_000, ask=ask, **more)
    return [item["source_ref"]["object_id"] for item in result["evidence"]], result.get("note")


def test_the_record_the_model_names_comes_first_even_without_a_shared_word(project):
    seen = []
    ids, note = found(project, ask_replying(lambda prompt: f"{number_of(prompt, 'Snodo')}|yes", seen))
    assert ids[0] == project.made[0] and len(ids) == len(set(ids)) and note is None
    assert "[decision] Snodo" in seen[0]
    assert not any(made in seen[0] for made in project.made)  # an identifier tells the model nothing


def test_only_near_records_are_said_to_be_only_near(project):
    ids, note = found(project, ask_replying(lambda prompt: f"{number_of(prompt, 'Pompa')}|no"))
    assert ids[0] == project.made[1] and "Nothing recorded" in note
    assert "Nothing recorded" in found(project, ask_replying("|no"))[1]


@pytest.mark.parametrize("reply", ["", "Certo!", "999|yes"])
def test_an_unusable_reply_leaves_the_ordinary_search(project, reply):
    plain, _note = found(project, None)
    assert found(project, ask_replying(reply))[0] == plain


def test_a_model_that_fails_leaves_the_ordinary_search(project):
    def ask(_prompt):
        raise RuntimeError("not loaded")
    assert found(project, ask) == found(project, None)


def test_a_record_outside_the_permission_is_not_even_listed(project):
    seen = []
    allowed = frozenset({("modeling", "decision", project.made[1])})
    ids, _note = found(project, ask_replying("1|yes", seen), allowed_refs=allowed)
    assert ids == [project.made[1]] and "Snodo" not in seen[0]


def test_a_memory_too_large_to_list_is_narrowed_first(project, monkeypatch):
    monkeypatch.setattr(record_chooser, "MAX_LISTED", 2)
    seen = []
    found(project, ask_replying("|no", seen))
    assert 1 <= seen[0].count("[decision]") <= 2


def test_no_local_model_no_reader(project, monkeypatch):
    from app.modules.ai.contracts import AIProviderHealth
    from app.modules.ai.providers.local_llamacpp_adapter import LocalLlamaCppAdapter

    monkeypatch.setattr(LocalLlamaCppAdapter, "health", lambda _self: AIProviderHealth.unavailable)
    assert record_chooser.local_reader(project.id) is None
    monkeypatch.setattr(LocalLlamaCppAdapter, "health", lambda _self: AIProviderHealth.healthy)
    calls = []
    record_chooser.local_reader(project.id, lambda **asked: calls.append(asked))("list")
    assert calls[0]["route_class"] == "local:llamacpp" and calls[0]["metadata"]["read_once_until"]
    assert calls[0]["metadata"]["cache_prompt"] is False
