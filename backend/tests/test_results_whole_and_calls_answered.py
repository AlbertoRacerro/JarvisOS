"""Results reach the local model whole (a 300,000-character result of python, a page and a file), and the checks that used
to refuse a call for its form or a public product name now answer."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.core import packs
from app.modules.agents.hermes import calc_run_tool, repo_read_tool
from app.modules.agents.hermes.browser_page_tool import execute_browser_page_read
from app.modules.agents.hermes.message_budget import DEFAULT_STEP_OVERHEAD, fit_local_messages
from app.modules.studio_runtime import runtime

WINDOW = 262_144
BIG = 300_000


def _python_text() -> str:
    limits = runtime.AppliedLimits(**{n: runtime.PROFILES["python"][n] for n in runtime.AppliedLimits.model_fields})
    record = runtime.RunRecord(source_sha256="a" * 64, limits=limits, mechanism=runtime.MECHANISM, duration_seconds=0.2,
                               classification="ok", stdout=("step done; the residual is small and the balance closes. " * 6_000)[:BIG])  # type: ignore[arg-type]
    return calc_run_tool._result_text(record)


def _page_text() -> str:
    html = "<html><body><p>" + ("Kinetics data row. " * 20_000)[:BIG] + "</p></body></html>"
    runner = lambda argv, timeout: (0, html, "")  # noqa: E731
    return execute_browser_page_read("https://example.com/big", runner=runner, dns_resolver=lambda _h: ["93.184.216.34"])["text"]


def _file_text(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    monkeypatch.setattr(repo_read_tool, "_repo_root", lambda: tmp_path)
    (tmp_path / "big.txt").write_text("".join(f"row {n:06d} of the file\n" for n in range(BIG // 23)))
    call = SimpleNamespace(capability_id="jarvis.repo_read", arguments={"op": "read", "path": "big.txt"}, session_ref=None)
    answer, _ = repo_read_tool.dispatch_repo_read_tool(call, "ws", "ok", route_class="local:llamacpp")  # type: ignore[arg-type]
    assert answer is not None and answer["truncated"] is False
    return str(answer["content"])


def test_a_300000_character_result_reaches_the_model_whole(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    results = [_python_text(), _page_text(), _file_text(monkeypatch, tmp_path)]
    assert all(len(text) >= 299_000 for text in results)
    for content in results:  # each one alone, as the newest result of a step
        messages: list[dict[str, Any]] = [{"role": "system", "content": "rules"}, {"role": "user", "content": "question"},
                                          {"role": "assistant", "content": "", "tool_calls": [
                                              {"id": "c0", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
                                          {"role": "tool", "tool_call_id": "c0", "content": content}]
        sent, payload = fit_local_messages(messages, [], "", DEFAULT_STEP_OVERHEAD, WINDOW)
        assert sent[-1]["content"] == content and payload is not None and payload["over_budget"] is False


def test_a_short_project_term_inside_another_word_is_no_mention(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(packs, "sensitivity_terms", lambda: ("ace", "alphaproject"))
    assert packs.pack_terms_in("https://huggingface.co/models?search=interface") == []
    assert packs.pack_terms_in("https://example.com/?q=ace pump") == ["ace"]
    assert packs.pack_terms_in("https://example.com/x/myalphaproject2") == ["alphaproject"]


def test_a_field_the_operation_does_not_take_is_left_out_and_said(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(repo_read_tool, "_repo_root", lambda: tmp_path)
    (tmp_path / "a.txt").write_text("one\ntwo\n")
    call = SimpleNamespace(capability_id="jarvis.repo_read", session_ref=None, arguments={
        "op": "read", "path": "a.txt", "limit": 200, "scope": "public", "days": 3, "query": "x"})
    answer, _ = repo_read_tool.dispatch_repo_read_tool(call, "ws", "ok", route_class="local:llamacpp")  # type: ignore[arg-type]
    assert answer is not None and answer["content"] == "one\ntwo" and "days" in answer["not_used"]


def test_a_technical_failure_names_the_tool_that_can_do_the_job() -> None:
    from app.modules.agents.hermes.refusals import other_way

    assert "jarvis_shell" in str(other_way("mcp__jarvis__jarvis_browser_page_read", {"status": "blocked_by_challenge"}))
    assert other_way("mcp__jarvis__jarvis_browser_page_read", {"status": "succeeded"}) is None
    assert other_way("mcp__jarvis__jarvis_python", {"status": "error"}) is None
