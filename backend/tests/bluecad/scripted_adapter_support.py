"""Scripted offline provider adapter for BLUECAD tests."""

from __future__ import annotations


class ScriptedFakeBluecadAdapter:
    """Offline fake AIProviderAdapter for BLUECAD loop tests."""

    provider_id = "scaleway"

    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.prompts: list[str] = []

    def health(self):  # pragma: no cover - not used by run_ai_task
        return None

    def list_models(self):  # pragma: no cover - not used by run_ai_task
        return []

    def complete(self, request):
        from app.modules.ai.contracts import AIResponse, AIUsage

        prompt = request.prompt or ""
        self.prompts.append(prompt)
        if not self.responses:
            raise RuntimeError("scripted fake BLUECAD adapter exhausted")
        text = self.responses.pop(0)
        return AIResponse(
            provider_id="scaleway",
            model_id=request.model_preference or "scripted-bluecad-fake",
            request_id=request.request_id,
            text=text,
            content=text,
            usage=AIUsage(provider_id="scaleway", model_id=request.model_preference or "scripted-bluecad-fake", input_tokens=1, output_tokens=1),
            safety_status="allowed",
        )

    def stream(self, request):  # pragma: no cover - not used
        raise NotImplementedError

