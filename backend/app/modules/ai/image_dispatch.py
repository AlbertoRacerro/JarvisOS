"""Final, fail-closed eligibility for image-bearing local inference."""

from __future__ import annotations

from typing import Any

from app.modules.ai.execution import resolve_binding
from app.modules.local_ai.runtime import llama_cpp, model_registry


def active_vision_identity(entry: Any) -> str | None:
    """Return the active local model identity used for image-bearing dispatch."""
    if entry is None:
        return llama_cpp.llama_cpp_runtime_config().model_id
    qualification = getattr(entry, "qualification", None)
    if qualification == "under_qualification":
        return None
    if getattr(entry, "runtime", None) == "strata":
        return getattr(entry, "served_model", None) or getattr(entry, "id", None)
    if qualification == "default":
        return llama_cpp.llama_cpp_runtime_config().model_id
    return getattr(entry, "served_model", None) or getattr(entry, "id", None)


def image_dispatch_snapshot(route: str | None) -> tuple[str, str, str] | None:
    if not route or not route.startswith("local:"):
        return None
    try:
        binding, decision = resolve_binding(route)
        if (decision.blocked or binding is None or binding.provider_id != "local_llamacpp"
                or binding.requires_network or binding.execution_class != "local_compute"
                or not model_registry.active_model_reads_images()):
            return None
        entry = model_registry.get_active_model_entry()
        if entry is None:
            return route, binding.model_id, binding.model_id
        identity = active_vision_identity(entry)
        if not identity:
            return None
        if (getattr(entry, "runtime", None) != "strata"
                and getattr(entry, "qualification", None) == "default"
                and binding.model_id != identity):
            return None
        return route, binding.model_id, identity
    except Exception:
        return None


def image_dispatch_allowed(route: str | None, expected: tuple[str, str, str] | None = None) -> bool:
    current = image_dispatch_snapshot(route)
    return current is not None and (expected is None or current == expected)
