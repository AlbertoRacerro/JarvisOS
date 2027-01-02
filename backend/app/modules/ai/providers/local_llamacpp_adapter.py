from __future__ import annotations

import logging
import os
import re
from typing import Any
from urllib.parse import urlparse

import httpx

from app.modules.ai.contracts import (
    AIModelCapability,
    AIPrivacyClass,
    AIProviderError,
    AIProviderErrorCode,
    AIProviderHealth,
    AIRequest,
    AIResponse,
    AITaskType,
    AIUsage,
    AIUsageSource,
    ModelRegistryEntry,
)
from app.modules.ai.conversation_turns import conversation_turns, native_tools, with_native_calls
from app.modules.ai.live_usage import RunningRequest
from app.modules.local_ai.runtime.llama_cpp import get_llama_cpp_runtime_owner, llama_cpp_runtime_config

logger = logging.getLogger(__name__)

LOCAL_LLAMACPP_PROVIDER_ID = "local_llamacpp"
_ANSWER_NOW = "That is enough thinking. Write the answer to my message now, from these notes."
_CONCLUDE = "That is enough thinking. From these notes, write the answer now, or make the one call that it still needs."
_THINK_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL | re.IGNORECASE)


def _loopback_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}


class LocalLlamaCppAdapter:
    provider_id = LOCAL_LLAMACPP_PROVIDER_ID

    def __init__(self, *, client_factory: Any = httpx.Client) -> None:
        self._client_factory = client_factory

    def _base_url(self) -> str:
        from app.modules.local_ai.runtime.model_registry import get_active_model_entry

        active = get_active_model_entry()
        if active and active.runtime == "strata":
            host = active.host or "127.0.0.1"
            port = active.port or 8080
            url = f"http://[{host}]:{port}/v1" if ":" in host else f"http://{host}:{port}/v1"
            if not _loopback_url(url):
                raise ValueError("Strata endpoint must use HTTP loopback")
            return url.rstrip("/")
        url = llama_cpp_runtime_config().base_url
        if not _loopback_url(url):
            raise ValueError("llama-server endpoint must use HTTP loopback")
        return url.rstrip("/")

    def health(self) -> AIProviderHealth:
        from app.modules.local_ai.runtime.model_registry import get_active_model_entry

        active = get_active_model_entry()
        if active:
            if active.qualification == "under_qualification":
                return AIProviderHealth.unavailable
            if active.runtime == "strata":
                from app.modules.local_ai.runtime.host_start import get_strata_controller

                st = get_strata_controller().get_state(
                    active.id, active.host, active.port or 8080, active.served_model or ""
                )
                return AIProviderHealth.healthy if st.state == "ready" else AIProviderHealth.unavailable

        try:
            response = self._client_factory().get(f"{self._base_url().removesuffix('/v1')}/health", timeout=1.5)
            return AIProviderHealth.healthy if response.is_success else AIProviderHealth.unavailable
        except Exception:
            return AIProviderHealth.unavailable

    def list_models(self) -> list[ModelRegistryEntry]:
        from app.modules.local_ai.runtime.model_registry import get_active_model_entry

        active = get_active_model_entry()
        if active and active.runtime == "strata":
            model_id = active.served_model or active.id
            display_name = f"Strata {active.label}"
        else:
            model_id = (
                active.id
                if (active and active.qualification != "default")
                else llama_cpp_runtime_config().model_id
            )
            display_name = f"llama.cpp {model_id}"
        return [ModelRegistryEntry(
            model_id=model_id, provider_id=self.provider_id, provider_model_name=model_id,
            display_name=display_name, enabled=True,
            capabilities={AIModelCapability.chat_text, AIModelCapability.long_context},
            allowed_privacy_classes={AIPrivacyClass.public, AIPrivacyClass.internal},
            notes="Local model over its loopback OpenAI-compatible API.",
        )]

    def complete(self, request: AIRequest) -> AIResponse:
        from app.modules.local_ai.runtime.model_registry import get_active_model_entry

        active_entry = get_active_model_entry()

        if active_entry and active_entry.qualification == "under_qualification":
            model_id = active_entry.served_model or active_entry.id
            return AIResponse(
                provider_id=self.provider_id, model_id=model_id, request_id=request.request_id,
                correlation_id=request.correlation_id, finish_reason="error", safety_status="allowed",
                usage=AIUsage(provider_id=self.provider_id, model_id=model_id),
                error=AIProviderError(code=AIProviderErrorCode.provider_unavailable,
                                      message="Default local model is not loaded.", retryable=True),
            )

        strata_state: str | None = None
        if active_entry and active_entry.runtime == "strata":
            from app.modules.local_ai.runtime.host_start import get_strata_controller

            strata_state = get_strata_controller().get_state(
                active_entry.id, active_entry.host, active_entry.port or 8080, active_entry.served_model or ""
            ).state
        if active_entry and strata_state == "loading":
            model_id = active_entry.served_model or active_entry.id
            return AIResponse(
                provider_id=self.provider_id, model_id=model_id, request_id=request.request_id,
                correlation_id=request.correlation_id, finish_reason="error", safety_status="allowed",
                usage=AIUsage(provider_id=self.provider_id, model_id=model_id),
                error=AIProviderError(code=AIProviderErrorCode.provider_unavailable,
                                      message="Local model is still loading.", retryable=True),
            )

        base_url = self._base_url()
        session = request.metadata.get("session") if request.metadata else None
        if active_entry and active_entry.runtime == "strata":
            model_id = active_entry.served_model or active_entry.id
            # Lets "answer now" and "stop" reach this conversation's request while it runs.
            headers: dict[str, str] = {"X-Session-Id": session} if session else {}
        else:
            model_id = request.model_preference or (
                active_entry.id
                if (active_entry and active_entry.qualification != "default")
                else llama_cpp_runtime_config().model_id
            )
            headers = get_llama_cpp_runtime_owner().auth_headers()
        # Same precedence as the Ollama route: the assembled prompt carries the Jarvis envelope.
        own_tools: list[dict[str, Any]] = []
        if request.prompt is not None:
            content: Any = request.prompt
            reads_images = (active_entry.vision if active_entry and active_entry.vision is not None
                            else getattr(llama_cpp_runtime_config(), "vision", False))
            if request.images and reads_images:
                # OpenAI-compatible multimodal parts; needs a server started with image input.
                content = [{"type": "text", "text": request.prompt},
                           *({"type": "image_url", "image_url": {"url": image}} for image in request.images)]
            messages = [{"role": "user", "content": content}]
            until = (request.metadata or {}).get("read_once_until")
            if isinstance(until, str) and isinstance(content, str) and until in content:
                # The server keeps what it has read of a system message: a long list is read once, not at every question.
                before, _, after = content.partition(until)
                messages = [{"role": "system", "content": before + until.rstrip()}, {"role": "user", "content": after}]
            if (active_entry and active_entry.runtime == "strata" and request.metadata
                    and request.metadata.get("agent_step")):
                parts = content[1:] if isinstance(content, list) else []
                if active_entry.native_tools:
                    own_tools = native_tools(request.prompt, request.structured_output_schema)
                messages = conversation_turns(request.prompt, parts, bool(active_entry.native_tools)) or messages
                if active_entry.note and messages[0].get("role") == "system":
                    messages[0] = {**messages[0], "content": f"{messages[0]['content']}\n\n{active_entry.note}"}
        else:
            messages = [message.model_dump() for message in request.messages]
        if request.temperature is not None:
            temperature: float = request.temperature
        elif active_entry and active_entry.temperature is not None:
            temperature = active_entry.temperature
        else:
            temperature = 0

        payload: dict[str, Any] = {
            "model": model_id,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": request.max_output_tokens or 2048,
            "stream": False,
        }
        cache_prompt = request.metadata.get("cache_prompt") if request.metadata else None
        if cache_prompt is False or (isinstance(cache_prompt, str) and cache_prompt.strip().lower() == "false"):
            payload["cache_prompt"] = False
        if active_entry:
            if active_entry.top_p is not None:
                payload["top_p"] = active_entry.top_p
            if active_entry.top_k is not None:
                payload["top_k"] = active_entry.top_k
            if active_entry.min_p is not None:
                payload["min_p"] = active_entry.min_p

        schema_enabled = os.getenv("JARVIS_LLAMA_JSON_SCHEMA", "true").lower() not in {"0", "false", "no", "off"}
        if own_tools:
            payload["tools"] = own_tools
            if request.structured_output_schema is None:
                payload["tool_choice"] = "none"  # the step that asks for the final answer
        elif request.structured_output_schema is not None and schema_enabled:
            payload["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "jarvis_agent_response", "strict": True,
                "schema": request.structured_output_schema,
            }}
        # The model's own entry decides; the shared setting is for models that do not state it.
        thinking = active_entry.thinking if active_entry and active_entry.thinking else llama_cpp_runtime_config().thinking
        if thinking in {"on", "off"}:
            payload["chat_template_kwargs"] = {"enable_thinking": thinking == "on"}
        if active_entry:
            is_final_or_routing = False
            if request.metadata and request.metadata.get("reasoning_phase") == "final":
                is_final_or_routing = True
            elif request.task_type in {AITaskType.smoke_console_test, AITaskType.smoke_test}:
                is_final_or_routing = True
            else:
                task_str = str(getattr(request.task_type, "value", request.task_type)).lower()
                if any(k in task_str for k in ("routing", "classification", "smoke")):
                    is_final_or_routing = True

            effort = (
                active_entry.reasoning_effort_final
                if is_final_or_routing
                else active_entry.reasoning_effort_analysis
            )
            chosen = request.metadata.get("reasoning_effort") if request.metadata else None
            if effort is not None and (chosen == "low" or (chosen in {"medium", "high"} and not is_final_or_routing)):
                effort = str(chosen)  # The user's choice, or low for a light turn (spec 375); composing stays quick.
            if chosen == "none":  # a choice, not an answer: no reasoning at all
                if active_entry.effort_words:
                    # A server that cannot switch the reasoning off says so with its own word for "none".
                    payload["reasoning_effort"] = active_entry.effort_words.get("none", "none")
                else:
                    payload["chat_template_kwargs"] = {"enable_thinking": False}
            elif effort is not None and active_entry.effort_words:
                payload["reasoning_effort"] = active_entry.effort_words[effort]
            elif effort is not None:
                payload.setdefault("chat_template_kwargs", {})["reasoning_effort"] = effort
        client = self._client_factory()
        schema_fallback = False
        note_tokens = 0
        running = RunningRequest(str(session)) if session else None
        try:
            request_url = f"{base_url}/chat/completions"
            timeout = llama_cpp_runtime_config().request_timeout_s
            wait = (request.metadata or {}).get("give_up_after_s")
            if isinstance(wait, (int, float)) and not isinstance(wait, bool) and wait > 0:
                timeout = min(timeout, wait)  # whoever asks has another way when the model is busy with an answer

            def ask(content: dict[str, Any]) -> Any:
                if running is None:
                    response = client.post(request_url, json=content, headers=headers, timeout=timeout)
                    response.raise_for_status()
                    return response.json()
                # A conversation is read as it is written, so its reasoning can be shown meanwhile.
                streamed = {**content, "stream": True, "stream_options": {"include_usage": True}}
                keeps_limit = (request.metadata or {}).get("keeps_limit") == "true"
                if active_entry and active_entry.runtime == "strata" and not keeps_limit:
                    del streamed["max_tokens"]  # it may think as long as its memory allows; the user can end it
                elif keeps_limit and isinstance(content.get("max_tokens"), int):
                    running.thinks_at_most = content["max_tokens"] // 2  # nobody sees it: all thinking and no answer is lost work
                with running:  # both requests: a stop between them is heard too
                    with client.stream("POST", request_url, json=streamed, headers=headers, timeout=timeout,
                                       extensions={"trace": running.trace}) as response:
                        if response.is_error:
                            response.read()
                        response.raise_for_status()
                        whole = running.read(response.iter_bytes())
                    return whole if whole is not None else conclude_from_notes(content)

            def conclude_from_notes(content: dict[str, Any]) -> Any:
                """The same request again, with what it thought given back as its notes: reading it costs little, and no word is lost."""
                assert running is not None
                nonlocal note_tokens
                note_tokens = running.pieces
                notes = "".join(running.thinking).strip()
                again = {**content, "messages": [
                    *content["messages"], *([{"role": "assistant", "content": f"My notes so far:\n{notes}"}] if notes else []),
                    {"role": "user", "content": _ANSWER_NOW if running.concluding else _CONCLUDE}]}
                if running.concluding and own_tools:
                    again["tool_choice"] = "none"
                if active_entry and active_entry.effort_words:
                    again["reasoning_effort"] = active_entry.effort_words.get("none", "none")
                else:
                    again["chat_template_kwargs"] = {"enable_thinking": False}
                return ask(again)

            try:
                body_raw = ask(payload)
            except httpx.HTTPStatusError as exc:
                if not _is_schema_rejection(exc):
                    raise
                logger.warning("llama-server rejected JSON schema; retrying once without response_format")
                retry_payload = dict(payload)
                retry_payload.pop("response_format", None)
                body_raw = ask(retry_payload)
                schema_fallback = True
            if not isinstance(body_raw, dict):
                raise ValueError("llama-server response must be an object")
            body: dict[str, Any] = body_raw
        except Exception as exc:
            if running is not None and running.aborted:
                return AIResponse(
                    provider_id=self.provider_id, model_id=model_id, request_id=request.request_id,
                    correlation_id=request.correlation_id, finish_reason="error", safety_status="allowed",
                    usage=AIUsage(provider_id=self.provider_id, model_id=model_id),
                    error=AIProviderError(code=AIProviderErrorCode.stopped,
                                          message="Stopped by the user.", retryable=False),
                )
            # Bounded cause only (HTTP status or exception class); never prompt or body text.
            cause = (f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError)
                     else type(exc).__name__)
            logger.warning("llama-server request failed: %s", cause)
            recovery_in_progress = False
            if isinstance(exc, httpx.RequestError):
                recovery = get_llama_cpp_runtime_owner().recover_if_crashed()
                recovery_in_progress = recovery.get("reason_code") == "LLAMACPP_RECOVERING"
            failure_message = f"Local llama-server request failed ({cause})."
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 503:
                failure_message += " Local model is still loading."
            if recovery_in_progress:
                failure_message += " Automatic recovery is in progress."
            return AIResponse(
                provider_id=self.provider_id, model_id=model_id, request_id=request.request_id,
                correlation_id=request.correlation_id, finish_reason="error", safety_status="allowed",
                usage=AIUsage(provider_id=self.provider_id, model_id=model_id),
                error=AIProviderError(code=AIProviderErrorCode.provider_unavailable,
                                      message=failure_message, retryable=True),
            )
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()
        choices = body.get("choices")
        choice: dict[str, Any] = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        message_raw = choice.get("message")
        message: dict[str, Any] = message_raw if isinstance(message_raw, dict) else {}
        content_raw = message.get("content")
        reasoning_raw = message.get("reasoning_content")
        content = content_raw if isinstance(content_raw, str) else ""
        reasoning = reasoning_raw if isinstance(reasoning_raw, str) else ""
        think = "".join(_THINK_RE.findall(content))
        said = _THINK_RE.sub("", content).strip()
        visible = with_native_calls(said, message.get("tool_calls"))
        if said and visible != said:
            reasoning = f"{reasoning}\n{said}".strip()  # what it said beside a call stays with its reasoning
        usage_value = body.get("usage")
        usage_raw: dict[str, Any] = usage_value if isinstance(usage_value, dict) else {}
        reasoning_tokens = _positive_int(usage_raw.get("reasoning_tokens"))
        prompt_tokens = _positive_int(usage_raw.get("prompt_tokens"))
        completion_tokens = _positive_int(usage_raw.get("completion_tokens"))
        timings_value = body.get("timings")
        timings: dict[str, Any] = timings_value if isinstance(timings_value, dict) else {}
        prompt_tokens_details = usage_raw.get("prompt_tokens_details")
        cached_raw = prompt_tokens_details.get("cached_tokens") if isinstance(prompt_tokens_details, dict) else None
        cache_read_tokens = _optional_count(cached_raw)
        if cache_read_tokens is None:
            cache_read_tokens = _optional_count(timings.get("cache_n"))
        prompt_supplied = any(
            _valid_count(value) for value in (usage_raw.get("prompt_tokens"), timings.get("prompt_n"))
        )
        completion_supplied = any(_valid_count(value) for value in (
            usage_raw.get("completion_tokens"), timings.get("predicted_n")))
        if not _valid_count(usage_raw.get("prompt_tokens")):
            if _valid_count(timings.get("prompt_n")):
                cached = _optional_count(timings.get("cache_n"))
                if cached is None:
                    cached = cache_read_tokens
                prompt_tokens = _positive_int(timings.get("prompt_n")) + (cached or 0)
            else:
                prompt_tokens = 0
        if cache_read_tokens is not None and (not prompt_supplied or cache_read_tokens > prompt_tokens):
            cache_read_tokens = None
        if not _valid_count(usage_raw.get("completion_tokens")):
            completion_tokens = _positive_int(timings.get("predicted_n"))
        if note_tokens:
            # Count the notes once as reasoning. Cache hits cannot be attributed to the adjusted input.
            cache_read_tokens = None
            if completion_supplied:
                completion_tokens += note_tokens
                reasoning_tokens += note_tokens
                if prompt_supplied:
                    prompt_tokens = max(0, prompt_tokens - note_tokens)
        if completion_tokens and reasoning_tokens:
            completion_tokens = max(0, completion_tokens - reasoning_tokens)
        elif reasoning_tokens == 0:
            details = usage_raw.get("completion_tokens_details")
            reasoning_tokens = _positive_int(details.get("reasoning_tokens")) if isinstance(details, dict) else 0
            completion_tokens = max(0, completion_tokens - reasoning_tokens)
        finish = choice.get("finish_reason")
        finish = finish if finish in {"stop", "length"} else "error" if finish in {"error", "content_filter"} else None
        total = prompt_tokens + completion_tokens + reasoning_tokens
        return AIResponse(
            provider_id=self.provider_id, model_id=model_id, request_id=request.request_id,
            correlation_id=request.correlation_id, text=visible, content=visible,
            usage=AIUsage(provider_id=self.provider_id, model_id=model_id,
                          input_tokens=prompt_tokens, output_tokens=completion_tokens + reasoning_tokens,
                          total_tokens=total if total else None,
                          cache_read_tokens=cache_read_tokens,
                          usage_source=(AIUsageSource.actual if prompt_supplied and completion_supplied
                                        else AIUsageSource.mixed if prompt_supplied or completion_supplied
                                        else AIUsageSource.estimated)),
            finish_reason=finish, safety_status="allowed",
            raw_provider_metadata={"reasoning_char_count": len(reasoning or think),
                                   "reasoning_tokens": reasoning_tokens,
                                   "prompt_count_supplied": prompt_supplied,
                                   "completion_count_supplied": completion_supplied,
                                   "timings": timings,
                                   "json_schema_fallback": schema_fallback},
            error=AIProviderError(code=AIProviderErrorCode.provider_response_invalid,
                                  message="llama-server reported an inference error.", retryable=False)
            if finish == "error" else None,
        )

    def stream(self, request: AIRequest) -> object:
        raise NotImplementedError("Local llama.cpp adapter streaming is not implemented.")


def _valid_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _optional_count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _positive_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _is_schema_rejection(exc: httpx.HTTPStatusError) -> bool:
    response = exc.response
    if response.status_code not in {400, 500}:
        return False
    try:
        body = response.text.lower()
    except Exception:
        return False
    return "response_format" in body or "grammar" in body or "schema" in body
