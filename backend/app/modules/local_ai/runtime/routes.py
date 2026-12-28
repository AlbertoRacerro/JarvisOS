from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.modules.local_ai.runtime.llama_cpp import get_llama_cpp_runtime_owner
from app.modules.local_ai.runtime.model_registry import (
    activate_model,
    get_local_worker_pause_status,
    list_models,
    restore_default,
    set_local_worker_pause,
    unload_active_model,
)

router = APIRouter(prefix="/local-ai/runtime/llama-cpp", tags=["local-ai-runtime"])
models_router = APIRouter(prefix="/local-ai/models", tags=["local-ai-runtime"])
workers_router = APIRouter(prefix="/local-ai/workers", tags=["local-ai-runtime"])


class LocalWorkerPauseRequest(BaseModel):
    paused: bool
    reason: str | None = None
    unload_model: bool = False


@models_router.get("")
def read_models() -> dict[str, object]:
    return list_models()


@workers_router.get("/pause")
def read_local_worker_pause() -> dict[str, object]:
    return get_local_worker_pause_status()


@workers_router.post("/pause")
def update_local_worker_pause(body: LocalWorkerPauseRequest) -> dict[str, object]:
    return set_local_worker_pause(
        paused=body.paused,
        reason=body.reason,
        unload_model=body.unload_model,
    )


@workers_router.post("/unload-vram")
def unload_local_model() -> dict[str, object]:
    from app.modules.local_ai.runtime import away_worker

    done = unload_active_model()
    away_worker.end_loan()  # the card stays free: no model comes back by itself
    return done


@models_router.post("/restore-default")
def restore_model() -> dict[str, object]:
    return restore_default()


@models_router.post("/{model_id}/activate")
def activate_registered_model(model_id: str) -> dict[str, object]:
    return activate_model(model_id)


@router.get("")
def read_llama_cpp_status() -> dict[str, object]:
    return get_llama_cpp_runtime_owner().status()


@router.post("/{action}")
def control_llama_cpp(action: str) -> dict[str, object]:
    owner = get_llama_cpp_runtime_owner()
    if action == "start":
        return owner.start()
    if action == "stop":
        return owner.stop()
    if action == "restart":
        return owner.restart()
    if action == "verify-digest":
        return owner.verify_digest()
    raise HTTPException(status_code=404, detail="Unknown llama.cpp runtime action.")
