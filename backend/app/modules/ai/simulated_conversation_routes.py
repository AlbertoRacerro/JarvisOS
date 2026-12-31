from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.modules.ai.simulated_conversations import (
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

router = APIRouter(prefix="/simulated-conversations", tags=["ai-simulated-conversations"])


@router.get("", response_model=list[SimulatedConversationSummary])
def list_simulated_conversations_endpoint(
    workspace_id: str | None = Query(default=None),
) -> list[SimulatedConversationSummary]:
    return list_simulated_conversations(workspace_id=workspace_id)


@router.get("/{conversation_id}", response_model=SimulatedConversationDetail)
def get_simulated_conversation_endpoint(conversation_id: str) -> SimulatedConversationDetail:
    try:
        return get_simulated_conversation(conversation_id)
    except SimulatedConversationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("", response_model=SimulatedConversationDetail)
def import_simulated_conversation_endpoint(
    payload: SimulatedConversationImport,
) -> SimulatedConversationDetail:
    try:
        return import_simulated_conversation(payload)
    except SimulatedConversationValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{conversation_id}/feedback", response_model=list[SimulatedConversationFeedbackRead])
def list_simulated_conversation_feedback_endpoint(
    conversation_id: str,
) -> list[SimulatedConversationFeedbackRead]:
    try:
        return list_simulated_conversation_feedback(conversation_id)
    except SimulatedConversationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{conversation_id}/feedback", response_model=SimulatedConversationFeedbackRead)
def add_simulated_conversation_feedback_endpoint(
    conversation_id: str,
    payload: SimulatedConversationFeedbackCreate,
) -> SimulatedConversationFeedbackRead:
    try:
        return add_simulated_conversation_feedback(conversation_id, payload)
    except SimulatedConversationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SimulatedConversationValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
