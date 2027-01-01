from __future__ import annotations

import tempfile

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from app.modules.voice.service import Transcript, VoiceError, VoiceStatus, get_dictation_owner

router = APIRouter(prefix="/voice", tags=["voice"])


@router.get("/status", response_model=VoiceStatus)
def read_voice_status() -> VoiceStatus:
    return get_dictation_owner().status()


@router.post("/prepare", response_model=VoiceStatus)
def prepare_voice() -> VoiceStatus:
    return get_dictation_owner().prepare()


@router.post("/transcribe", response_model=Transcript)
async def transcribe_voice(request: Request) -> Transcript:
    try:
        with tempfile.NamedTemporaryFile(suffix=".audio") as handle:
            async for chunk in request.stream():
                if chunk:
                    await run_in_threadpool(handle.write, chunk)
            await run_in_threadpool(handle.flush)
            return await run_in_threadpool(get_dictation_owner().transcribe, handle.name)
    except VoiceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
