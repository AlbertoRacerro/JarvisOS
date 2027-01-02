from __future__ import annotations

import json
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.routing import APIRoute

from app.modules.ai.simulated_conversations import (
    SimulatedConversationConflictError,
    SimulatedConversationDetail,
    SimulatedConversationFeedbackCreate,
    SimulatedConversationFeedbackRead,
    SimulatedConversationImport,
    SimulatedConversationNotFoundError,
    SimulatedConversationSummary,
    SimulatedConversationValidationError,
    add_simulated_conversation_feedback,
    get_simulated_conversation,
    import_simulated_conversation,
    list_simulated_conversation_feedback,
    list_simulated_conversations,
)


class _StrictFiniteJsonRoute(APIRoute):
    """Reject non-finite JSON constants (NaN, Infinity, -Infinity) with 422 before FastAPI echoes them."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_route_handler = super().get_route_handler()

        async def strict_handler(request: Request) -> Response:
            if request.method in {"POST", "PUT", "PATCH"}:
                raw_body = await request.body()
                if raw_body:
                    def _reject_constant(token: str) -> None:
                        raise ValueError(f"Non-finite JSON constant is not allowed: {token}")

                    try:
                        json.loads(raw_body, parse_constant=_reject_constant)
                    except (UnicodeDecodeError, ValueError) as exc:
                        raise HTTPException(status_code=422, detail=str(exc)) from exc
            return await original_route_handler(request)

        return strict_handler


router = APIRouter(
    prefix="/simulated-conversations",
    tags=["ai-simulated-conversations"],
    route_class=_StrictFiniteJsonRoute,
)


@router.get("", response_model=list[SimulatedConversationSummary])
def list_simulated_conversations_endpoint(
    workspace_id: str | None = Query(
        default=None,
        description="Optional workspace scope; returns matching workspace records plus global (workspace_id=null) records.",
    ),
) -> list[SimulatedConversationSummary]:
    try:
        return list_simulated_conversations(workspace_id=workspace_id)
    except SimulatedConversationValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{conversation_id}", response_model=SimulatedConversationDetail)
def get_simulated_conversation_endpoint(
    conversation_id: str,
    workspace_id: str | None = Query(
        default=None,
        description="Optional workspace scope check. When omitted (single-user local mode), returns the conversation by id; when supplied, rejects mismatched non-global conversations while keeping global (workspace_id=null) records visible.",
    ),
) -> SimulatedConversationDetail:
    try:
        return get_simulated_conversation(conversation_id, workspace_id=workspace_id)
    except SimulatedConversationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SimulatedConversationValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("", response_model=SimulatedConversationDetail)
def import_simulated_conversation_endpoint(
    payload: SimulatedConversationImport,
) -> SimulatedConversationDetail:
    try:
        return import_simulated_conversation(payload)
    except SimulatedConversationConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SimulatedConversationValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{conversation_id}/feedback", response_model=list[SimulatedConversationFeedbackRead])
def list_simulated_conversation_feedback_endpoint(
    conversation_id: str,
    workspace_id: str | None = Query(
        default=None,
        description="Optional workspace scope check. Global (workspace_id=null) records remain visible.",
    ),
) -> list[SimulatedConversationFeedbackRead]:
    try:
        return list_simulated_conversation_feedback(conversation_id, workspace_id=workspace_id)
    except SimulatedConversationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SimulatedConversationValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/{conversation_id}/feedback", response_model=SimulatedConversationFeedbackRead)
def add_simulated_conversation_feedback_endpoint(
    conversation_id: str,
    payload: SimulatedConversationFeedbackCreate,
    workspace_id: str | None = Query(
        default=None,
        description="Optional workspace scope check. Global (workspace_id=null) records remain visible.",
    ),
) -> SimulatedConversationFeedbackRead:
    try:
        return add_simulated_conversation_feedback(
            conversation_id,
            payload,
            workspace_id=workspace_id,
        )
    except SimulatedConversationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SimulatedConversationValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
