"""What leaves for a public search engine is made generic first, and never tells what it protects."""

import json
from types import SimpleNamespace

import pytest

from app.core import packs
from app.modules.consult import managed_search, mcp_server, outgoing_query
from app.modules.consult.outgoing_query import loosen_numbers, prepare_outgoing_query, search_words_in

SHEET = "Project sheet: Zephyr. Decisions that hold: sponge ring, four tubes of 2 m."


def _model(*changes, seen=None):
    def run(**kwargs):
        if seen is not None:
            seen.append(kwargs)
        return SimpleNamespace(response=SimpleNamespace(text=json.dumps(
            {"changes": [{"cut": cut, "put": put} for cut, put in changes]})))
    return run


@pytest.fixture(autouse=True)
def _project(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path))
    from app.core.database import initialize_database

    initialize_database()
    monkeypatch.setattr(outgoing_query, "project_sheet", lambda _workspace: SHEET)
    monkeypatch.setattr(packs, "sensitivity_terms", lambda: ("zephyr",))


def test_an_ordinary_query_leaves_word_for_word():
    prepared = prepare_outgoing_query("peristaltic pump price", "w", runner=_model())
    assert (prepared.text, prepared.removed) == ("peristaltic pump price", "")


def test_the_local_model_cuts_and_widens_and_reads_the_sheet():
    seen: list = []
    prepared = prepare_outgoing_query("pump 4.2 L/min for our Zephyr prototype", "w",
                                      runner=_model(("4.2 L/min", "1-10 L/min"), ("for our Zephyr prototype", ""), seen=seen))
    assert prepared.text == "pump 1-10 L/min" and "for our Zephyr prototype" in prepared.removed
    assert SHEET in seen[0]["user_prompt"] and seen[0]["route_class"].startswith("local:")


def test_a_word_of_the_private_sheet_never_enters_the_query():
    prepared = prepare_outgoing_query("cleaning ring for pipes", "w", runner=_model(("ring", "sponge element")))
    assert prepared.text == "cleaning element for pipes"


def test_a_change_that_takes_nothing_away_is_ignored():
    assert prepare_outgoing_query("pump 620", "w", runner=_model(("620", "620R"), ("absent", "x"))).text == "pump 620"


@pytest.mark.parametrize("answer", [RuntimeError("down"), "not json"])
def test_nothing_leaves_when_the_local_model_does_not_answer(monkeypatch, answer):
    def run(**_kwargs):
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(response=SimpleNamespace(text=answer))

    monkeypatch.setattr(outgoing_query, "run_ai_task", run)
    monkeypatch.setattr(mcp_server, "managed_search", lambda *_a: pytest.fail("a query left unchecked"))
    assert prepare_outgoing_query("pump", "w").text is None
    assert mcp_server.execute_web_search("pump", workspace_id="w")["error"].startswith("search_guard_blocked:")


@pytest.mark.parametrize(("query", "sent"), [
    ("PMMA tube 127.4 mm wall 5 mm length 2 m", "PMMA tube 130 mm wall length"),
    ("tube 100 x 5 x 2000 mm price", "tube 100 mm price"),
    ("pump 1-10 L/min 0.527 bar", "pump 1-10 L/min 0.53 bar"),
    ("tubo da 100-150 mm", "tubo da 100-150 mm"),
    ("Watson-Marlow 505L, Arduino Mega 2560 rev3, 12.8 V", "Watson-Marlow 505L, Arduino Mega 2560 rev3, 12.8 V"),
    ("serbatoio 63,5 L pompa 4,25 L/min", "serbatoio 64 L pompa 4.2 L/min"),
    ("AISI 316 L in seawater, ISO 10993, WG600S", "AISI 316 L in seawater, ISO 10993, WG600S"),
    ("pipe flow at 0.3 m/s and 25 °C", "pipe flow at 0.3 m/s and 25 °C"),
])
def test_one_size_at_most_and_two_figures(query, sent):
    assert loosen_numbers(query) == sent


def test_a_search_box_reached_through_an_address_counts_as_a_search():
    assert search_words_in("https://shop.example/s?k=pump+for+zephyr&page=2") == "pump for zephyr"
    assert search_words_in("https://shop.example/pump-5-l-min?variant=12") == ""


def test_the_managed_engine_answers_first_and_says_what_was_sent(monkeypatch):
    monkeypatch.setattr(outgoing_query, "run_ai_task", _model(("4.2 L/min", "1-10 L/min")))
    asked = []
    monkeypatch.setattr(mcp_server, "managed_search", lambda query, _count: asked.append(query) or [
        {"title": "Pump", "url": "https://shop.example/p", "content": "price 10"}])
    found = mcp_server.execute_web_search("pump 4.2 L/min", workspace_id="w")
    assert asked == ["pump 1-10 L/min"] == [found["searched_as"]] and found["results"][0]["content"] == "price 10"


def test_a_private_word_left_by_the_model_still_stops_the_search(monkeypatch):
    monkeypatch.setattr(mcp_server, "managed_search", lambda *_a: pytest.fail("a private word left"))
    assert mcp_server.execute_web_search("zephyr pump", workspace_id="w")["error"] == "search_guard_blocked:pack_term"


def test_the_managed_engine_is_off_until_configured(monkeypatch, tmp_path):
    monkeypatch.delenv(managed_search.HOME_ENV, raising=False)
    assert managed_search.managed_search("pump", 5) is None
    fake = tmp_path / "venv" / "bin" / "python"
    fake.parent.mkdir(parents=True)
    fake.write_text('#!/bin/sh\ncat >/dev/null\necho noise\n'
                    'echo \'{"success": true, "data": {"web": [{"title": "P", "url": "https://a.b", "description": "x  y"}]}}\'\n')
    fake.chmod(0o755)
    monkeypatch.setenv(managed_search.HOME_ENV, str(tmp_path))
    monkeypatch.setenv("JARVIS_HERMES_VENV", str(tmp_path / "venv"))
    assert managed_search.managed_search("pump", 5) == [{"title": "P", "url": "https://a.b", "content": "x y"}]
