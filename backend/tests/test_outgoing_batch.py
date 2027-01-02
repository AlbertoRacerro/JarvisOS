"""Searches and addresses written together are judged by one model call, a verdict for each."""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from app.core import packs
from app.modules.consult import outgoing_query
from app.modules.consult.outgoing_query import prepare_outgoing_query

SHEET = "Project sheet: Zephyr. Decisions that hold: sponge ring, four tubes of 2 m."


@pytest.fixture(autouse=True)
def _project(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path))
    from app.core.database import initialize_database

    initialize_database()
    monkeypatch.setattr(outgoing_query, "project_sheet", lambda _workspace: SHEET)
    monkeypatch.setattr(packs, "sensitivity_terms", lambda: ("zephyr",))
    monkeypatch.setattr(outgoing_query, "_GATHER_S", 0.4)


def _run_together(queries: list[str], runner) -> dict[str, outgoing_query.OutgoingQuery]:
    results: dict[str, outgoing_query.OutgoingQuery] = {}

    def one(text: str) -> None:
        results[text] = prepare_outgoing_query(text, "w", runner=runner)

    threads = [threading.Thread(target=one, args=(text,)) for text in queries]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    return results


def _reply(payload: object) -> SimpleNamespace:
    return SimpleNamespace(response=SimpleNamespace(text=json.dumps(payload)))


def test_three_queries_written_together_cost_one_model_call() -> None:
    calls: list[dict] = []

    def runner(**kwargs):
        calls.append(kwargs)
        shown = [line.split(". ", 1) for line in kwargs["user_prompt"].splitlines()
                 if line[:1].isdigit() and ". " in line[:4]]
        verdicts = []
        for number, text in shown:  # the verdict is given by the number the query was shown with
            if "Zephyr" in text:
                verdicts.append({"n": int(number), "tells_the_design": True,
                                 "changes": [{"cut": "4.2 L/min", "put": "1-10 L/min"}, {"cut": "for Zephyr", "put": ""}]})
            else:
                verdicts.append({"n": int(number), "tells_the_design": False, "changes": []})
        return _reply({"verdicts": verdicts})

    texts = ["pump price", "pump 4.2 L/min for Zephyr", "seal material EPDM"]
    results = _run_together(texts, runner)
    assert len(calls) == 1 and "numbered" in calls[0]["user_prompt"]
    assert calls[0]["metadata"]["cache_prompt"] is False
    assert results["pump price"].text == "pump price" and not results["pump price"].removed
    assert results["seal material EPDM"].text == "seal material EPDM"
    assert results["pump 4.2 L/min for Zephyr"].text == "pump 1-10 L/min"
    assert "for Zephyr" in results["pump 4.2 L/min for Zephyr"].removed


def test_a_query_without_a_clear_verdict_is_judged_alone() -> None:
    calls: list[dict] = []

    def runner(**kwargs):
        calls.append(kwargs)
        if "verdicts" in json.dumps(kwargs["structured_output_schema"]):
            return _reply({"verdicts": [{"n": 1, "tells_the_design": False, "changes": []},
                                        {"n": 2, "tells_the_design": "maybe", "changes": []}]})
        return _reply({"tells_the_design": False, "changes": []})

    results = _run_together(["first search", "second search"], runner)
    assert len(calls) == 2 and sum("verdicts" in json.dumps(c["structured_output_schema"]) for c in calls) == 1
    assert all(result.text is not None for result in results.values())


def test_a_failed_batch_judges_each_alone_and_nothing_leaves_unjudged() -> None:
    def runner(**kwargs):
        if "verdicts" in json.dumps(kwargs["structured_output_schema"]):
            raise RuntimeError("model down")
        raise ValueError("model down")

    results = _run_together(["first search", "second search"], runner)
    assert all(result.text is None for result in results.values())


def test_a_lone_query_is_judged_as_before() -> None:
    calls: list[dict] = []

    def runner(**kwargs):
        calls.append(kwargs)
        return _reply({"tells_the_design": False, "changes": []})

    assert prepare_outgoing_query("pump price", "w", runner=runner).text == "pump price"
    assert len(calls) == 1 and "verdicts" not in json.dumps(calls[0]["structured_output_schema"])
    assert calls[0]["metadata"]["cache_prompt"] is False
