"""Thinking and image input belong to the model entry, not to one setting shared by every local model."""
import json

import httpx
import pytest

from app.modules.ai import image_dispatch
from app.modules.ai.contracts import AIRequest, AITaskType
from app.modules.ai.providers import local_llamacpp_adapter as adapter_module
from app.modules.local_ai.runtime import llama_cpp, model_registry
from app.modules.local_ai.runtime.llama_cpp import LlamaCppRuntimeConfig
from app.modules.local_ai.runtime.model_registry import ModelEntry

IMAGE = "data:image/png;base64,AAAA"


def _sent(
    monkeypatch: pytest.MonkeyPatch,
    metadata: dict | None = None,
    *,
    images: list[str] | None = None,
    **fields,
) -> dict:
    shared = LlamaCppRuntimeConfig(binary_path="", model_path="", model_sha256="", model_id="m", thinking="off")
    monkeypatch.setattr(adapter_module, "llama_cpp_runtime_config", lambda: shared)
    monkeypatch.setattr(llama_cpp, "llama_cpp_runtime_config", lambda: shared)
    entry = ModelEntry(id="m", label="M", runtime="llama_cpp", qualification="default", **fields)
    monkeypatch.setattr(model_registry, "get_active_model_entry", lambda: entry)
    sent: dict = {}

    def answer(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})

    req_metadata = dict(metadata or {})
    if images:
        snapshot = image_dispatch.image_dispatch_snapshot("local:llamacpp")
        req_metadata.setdefault("selected_route_class", "local:llamacpp")
        req_metadata.setdefault("image_dispatch_expected", snapshot or ("local:llamacpp", "m", "m"))

    adapter_module.LocalLlamaCppAdapter(
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(answer))
    ).complete(AIRequest(
        task_type=AITaskType.synthesis,
        prompt="hello",
        model_preference="m",
        images=images or [],
        metadata=req_metadata,
    ))
    return sent


def test_a_model_that_states_thinking_keeps_it_when_the_shared_setting_is_off(monkeypatch):
    sent = _sent(monkeypatch, thinking="on", reasoning_effort_analysis="low", reasoning_effort_final="low")
    assert sent["chat_template_kwargs"] == {"enable_thinking": True, "reasoning_effort": "low"}


@pytest.mark.parametrize(("fields", "expected"), [({"thinking": "on"}, True), ({"thinking": "off"}, False), ({}, False)])
def test_the_entry_wins_and_the_shared_setting_fills_the_gap(monkeypatch, fields, expected):
    assert _sent(monkeypatch, **fields)["chat_template_kwargs"] == {"enable_thinking": expected}


@pytest.mark.parametrize("vision", [True, False, None])
def test_images_go_only_to_a_model_that_reads_them(monkeypatch, vision):
    if vision is True:
        content = _sent(monkeypatch, images=[IMAGE], vision=vision)["messages"][0]["content"]
        assert IMAGE in str(content)
        assert model_registry.active_model_reads_images() is True
    else:
        with pytest.raises(ValueError, match="withheld"):
            _sent(monkeypatch, images=[IMAGE], vision=vision)
        assert model_registry.active_model_reads_images() is False


def test_a_choice_is_made_without_reasoning(monkeypatch):
    fields = {"thinking": "on", "reasoning_effort_analysis": "low", "reasoning_effort_final": "low"}
    sent = _sent(monkeypatch, {"reasoning_effort": "none"}, **fields)
    assert sent["chat_template_kwargs"] == {"enable_thinking": False} and "reasoning_effort" not in sent
    words = {"low": "low", "medium": "high", "high": "max"}
    assert _sent(monkeypatch, {"reasoning_effort": "none"}, **fields, effort_words=words)["reasoning_effort"] == "none"
    words["none"] = "low"  # a server that takes "none" as "as long as you like"
    assert _sent(monkeypatch, {"reasoning_effort": "none"}, **fields, effort_words=words)["reasoning_effort"] == "low"
