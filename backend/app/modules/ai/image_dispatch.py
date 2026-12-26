"""Final, fail-closed eligibility for image-bearing local inference."""

from __future__ import annotations

from app.modules.ai.execution import resolve_binding
from app.modules.local_ai.runtime.model_registry import active_model_reads_images, get_active_model_entry


def image_dispatch_snapshot(route: str | None) -> tuple[str, str, str] | None:
    if not route or not route.startswith("local:"):
        return None
    try:
        binding, decision = resolve_binding(route)
        if (decision.blocked or binding is None or binding.provider_id != "local_llamacpp"
                or binding.requires_network or binding.execution_class != "local_compute"
                or not active_model_reads_images()):
            return None
        entry = get_active_model_entry()
        if entry is not None:
            if getattr(entry, "qualification", None) == "default":
                from app.modules.local_ai.runtime.llama_cpp import llama_cpp_runtime_config

                served = llama_cpp_runtime_config().model_id
            else:
                served = getattr(entry, "served_model", None) or entry.id
            if binding.model_id != served:
                return None
        return route, binding.model_id, entry.id if entry is not None else binding.model_id
    except Exception:
        return None


def image_dispatch_allowed(route: str | None, expected: tuple[str, str, str] | None = None) -> bool:
    current = image_dispatch_snapshot(route)
    return current is not None and (expected is None or current == expected)
