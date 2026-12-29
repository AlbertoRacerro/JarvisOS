"""Thinking and image input belong to the model entry, not to one setting shared by every local model."""
import json
from collections.abc import Callable, Iterator
from types import SimpleNamespace

import httpx
import pytest

from app.modules.ai import live_usage
from app.modules.ai.contracts import AIRequest, AIResponse, AITaskType
from app.modules.ai.providers import local_llamacpp_adapter as adapter_module
from app.modules.local_ai.runtime import host_start, llama_cpp, model_registry
from app.modules.local_ai.runtime.llama_cpp import LlamaCppRuntimeConfig
from app.modules.local_ai.runtime.model_registry import ModelEntry

IMAGE = "data:image/png;base64,AAAA"


def _sent(monkeypatch: pytest.MonkeyPatch, metadata: dict | None = None, **fields) -> dict:
    shared = LlamaCppRuntimeConfig(binary_path="", model_path="", model_sha256="", model_id="m", thinking="off")
    monkeypatch.setattr(adapter_module, "llama_cpp_runtime_config", lambda: shared)
    monkeypatch.setattr(llama_cpp, "llama_cpp_runtime_config", lambda: shared)
    entry = ModelEntry(id="m", label="M", runtime="llama_cpp", qualification="default", **fields)
    monkeypatch.setattr(model_registry, "get_active_model_entry", lambda: entry)
    sent: dict = {}

    def answer(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})

    adapter_module.LocalLlamaCppAdapter(
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(answer))
    ).complete(AIRequest(task_type=AITaskType.synthesis, prompt="hello", images=[IMAGE], metadata=metadata or {}))
    return sent


def test_a_model_that_states_thinking_keeps_it_when_the_shared_setting_is_off(monkeypatch):
    sent = _sent(monkeypatch, thinking="on", reasoning_effort_analysis="low", reasoning_effort_final="low")
    assert sent["chat_template_kwargs"] == {"enable_thinking": True, "reasoning_effort": "low"}


@pytest.mark.parametrize(("fields", "expected"), [({"thinking": "on"}, True), ({"thinking": "off"}, False), ({}, False)])
def test_the_entry_wins_and_the_shared_setting_fills_the_gap(monkeypatch, fields, expected):
    assert _sent(monkeypatch, **fields)["chat_template_kwargs"] == {"enable_thinking": expected}


@pytest.mark.parametrize("vision", [True, False, None])
def test_images_go_only_to_a_model_that_reads_them(monkeypatch, vision):
    content = _sent(monkeypatch, vision=vision)["messages"][0]["content"]
    assert (IMAGE in str(content)) is (vision is True)
    assert model_registry.active_model_reads_images() is (vision is True)


def test_a_choice_is_made_without_reasoning(monkeypatch):
    fields = {"thinking": "on", "reasoning_effort_analysis": "low", "reasoning_effort_final": "low"}
    sent = _sent(monkeypatch, {"reasoning_effort": "none"}, **fields)
    assert sent["chat_template_kwargs"] == {"enable_thinking": False} and "reasoning_effort" not in sent
    words = {"low": "low", "medium": "high", "high": "max"}
    assert _sent(monkeypatch, {"reasoning_effort": "none"}, **fields, effort_words=words)["reasoning_effort"] == "none"
    words["none"] = "low"  # a server that takes "none" as "as long as you like"
    assert _sent(monkeypatch, {"reasoning_effort": "none"}, **fields, effort_words=words)["reasoning_effort"] == "low"


def _thinks_first(monkeypatch: pytest.MonkeyPatch, metadata: dict, after: Callable[[int], None] = lambda _piece: None,
                  **fields) -> tuple[list[dict], AIResponse]:
    """A server that thinks for a hundred pieces, unless it is asked not to."""
    entry = ModelEntry(id="m", label="M", runtime="strata", qualification="qualified", thinking="on", reasoning_effort_analysis="low",
                       effort_words={"low": "low", "medium": "low", "high": "high", "none": "none"}, **fields)
    monkeypatch.setattr(model_registry, "get_active_model_entry", lambda: entry)
    monkeypatch.setattr(host_start, "get_strata_controller", lambda: SimpleNamespace(get_state=lambda *_: SimpleNamespace(state="ready")))
    asked: list[dict] = []

    def pieces(thinks: bool) -> Iterator[bytes]:
        for number in range(100 if thinks else 0):
            after(number)
            yield f'data: {{"choices": [{{"delta": {{"reasoning_content": "t{number} "}}}}]}}\n\n'.encode()
        yield b'data: {"choices": [{"delta": {"content": "The answer."}, "finish_reason": "stop"}]}\n\n'
        yield b'data: {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 5}}\n\ndata: [DONE]\n\n'

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content))
        return httpx.Response(200, content=pieces(asked[-1]["reasoning_effort"] != "none"))

    response = adapter_module.LocalLlamaCppAdapter(client_factory=lambda: httpx.Client(transport=httpx.MockTransport(answer))).complete(
        AIRequest(task_type=AITaskType.synthesis, prompt="hello", metadata={"session": "s", **metadata}, max_output_tokens=60))
    return asked, response


def test_told_to_answer_now_it_writes_from_what_it_thought_whatever_its_server_can_do(monkeypatch):
    asked, response = _thinks_first(monkeypatch, {}, lambda piece: piece == 20 and live_usage.conclude("s"))
    assert len(asked) == 2 and asked[1]["reasoning_effort"] == "none"
    notes, told = asked[1]["messages"][-2:]
    assert asked[1]["messages"][:-2] == asked[0]["messages"]  # what the server has already read
    assert notes["role"] == "assistant" and "t0 t1 " in notes["content"] and "t50" not in notes["content"]
    assert told["content"] == adapter_module._ANSWER_NOW
    assert response.text == "The answer." and response.usage.output_tokens == 5 + 21 and response.usage.input_tokens == 100 - 21
    assert live_usage.conclude("s") is False  # nothing is being written any more


def test_a_conversation_thinks_as_long_as_it_likes_and_hidden_work_ends_with_an_answer(monkeypatch):
    asked, _ = _thinks_first(monkeypatch, {})
    assert len(asked) == 1
    asked, response = _thinks_first(monkeypatch, {"keeps_limit": "true"})
    assert len(asked) == 2 and asked[1]["messages"][-1]["content"] == adapter_module._CONCLUDE
    assert response.text == "The answer."


def test_a_stop_is_heard_between_the_thought_and_its_answer(monkeypatch):
    def press(piece: int) -> None:
        if piece == 20:
            live_usage.conclude("s")
            live_usage._running["s"].aborted = True

    asked, response = _thinks_first(monkeypatch, {}, press)
    assert len(asked) == 1 and response.error is not None and response.error.code == "stopped"


def test_a_request_that_never_thinks_is_not_asked_again(monkeypatch):
    real = live_usage.RunningRequest.__enter__

    def pressed_at_once(self):
        self.concluding = True
        return real(self)

    monkeypatch.setattr(live_usage.RunningRequest, "__enter__", pressed_at_once)
    asked, response = _thinks_first(monkeypatch, {"reasoning_effort": "none"})
    assert len(asked) == 1 and response.text == "The answer."
