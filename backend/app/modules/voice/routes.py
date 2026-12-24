from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from app.modules.voice.service import MAX_AUDIO_BYTES, Transcript, VoiceError, VoiceStatus, get_dictation_owner

router = APIRouter(prefix="/voice", tags=["voice"])


@router.get("/status", response_model=VoiceStatus)
def read_voice_status() -> VoiceStatus:
    return get_dictation_owner().status()


@router.post("/prepare", response_model=VoiceStatus)
def prepare_voice() -> VoiceStatus:
    return get_dictation_owner().prepare()


@router.post("/transcribe", response_model=Transcript)
async def transcribe_voice(request: Request) -> Transcript:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="The recording is too long.")
    audio = await request.body()
    if len(audio) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="The recording is too long.")
    try:
        return await run_in_threadpool(get_dictation_owner().transcribe, audio)
    except VoiceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
