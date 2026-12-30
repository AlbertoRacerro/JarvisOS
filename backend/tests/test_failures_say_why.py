"""A script that dies and a check that does not answer say what happened."""

from __future__ import annotations

import pytest

from app.modules.agents.hermes import browser_page_tool, calc_run_tool
from app.modules.consult import outgoing_query
from app.modules.studio_runtime import runtime


@pytest.mark.parametrize(("code", "classification", "said"), [
    (137, "limit", "short of memory"), (-9, "limit", "short of memory"),
    (139, "error", "SIGSEGV"), (152, "limit", "the time limit of one script"),
])
def test_a_script_ended_by_a_signal_says_so(monkeypatch, code: int, classification: str, said: str) -> None:
    monkeypatch.setattr(runtime, "status", lambda: {"enabled": True, "available": True})
    monkeypatch.setattr(runtime, "_paths", lambda: ("bwrap", runtime.Path("/venv"), runtime.Path("/worker.py")))

    def launch(_args, scratch, _limits, *_stopped):
        (scratch / "stdout.log").write_text("first result 42\n")
        (scratch / "stderr.log").write_text("")
        return code, False

    monkeypatch.setattr(runtime, "_launch", launch)
    record = calc_run_tool._run_sandboxed("print(42)", lambda: False)
    text = calc_run_tool._result_text(record)
    assert record.classification == classification
    assert "first result 42" in text and said in text


def test_a_search_address_that_could_not_be_checked_is_not_called_private(monkeypatch) -> None:
    monkeypatch.setattr(outgoing_query, "prepare_outgoing_query", lambda *_a, **_k: outgoing_query.OutgoingQuery(None))
    result = browser_page_tool.execute_browser_page_read("https://huggingface.co/models?search=mistral", workspace_id=None)
    assert result["reason_code"] == outgoing_query.NOT_CHECKED
    assert "did not answer" in result["message"]
