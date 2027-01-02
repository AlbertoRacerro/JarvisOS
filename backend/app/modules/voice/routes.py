from __future__ import annotations

import asyncio
import tempfile

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from app.modules.voice.service import (
    Cancellation,
    DictationOwner,
    Transcript,
    VoiceError,
    VoiceStatus,
    get_dictation_owner,
    voice_temp_dir,
)

router = APIRouter(prefix="/voice", tags=["voice"])


async def _wait_for_disconnect(request: Request) -> None:
    while True:
        message = await request.receive()
        if message.get("type") == "http.disconnect":
            return


async def _run_transcription(owner: DictationOwner, path: str, cancellation: Cancellation) -> Transcript:
    async with owner.acquire_turn():
        if not cancellation.mark_started():
            raise VoiceError("Dictation cancelled.")
        return await run_in_threadpool(owner.transcribe, path, cancellation)


@router.get("/status", response_model=VoiceStatus)
def read_voice_status() -> VoiceStatus:
    return get_dictation_owner().status()


@router.post("/prepare", response_model=VoiceStatus)
def prepare_voice() -> VoiceStatus:
    return get_dictation_owner().prepare()


@router.post("/transcribe", response_model=Transcript)
async def transcribe_voice(request: Request) -> Transcript:
    try:
        with tempfile.NamedTemporaryFile(suffix=".audio", dir=voice_temp_dir()) as handle:
            async for chunk in request.stream():
                if chunk:
                    await run_in_threadpool(handle.write, chunk)
            await run_in_threadpool(handle.flush)
            owner = get_dictation_owner()
            cancellation = Cancellation()
            transcription = asyncio.create_task(_run_transcription(owner, handle.name, cancellation))
            disconnect = asyncio.create_task(_wait_for_disconnect(request))
            try:
                done, _ = await asyncio.wait({transcription, disconnect}, return_when=asyncio.FIRST_COMPLETED)
                if transcription in done:
                    return transcription.result()
                disconnect.result()
                raise HTTPException(status_code=499, detail="Client disconnected.")
            finally:
                disconnect.cancel()
                if not transcription.done() and not cancellation.cancel():
                    # Queued calls wait on the async turn lock and cancel without pinning a worker thread.
                    transcription.cancel()
                # Keep the upload alive until any started worker call has stopped using it.
                await asyncio.gather(transcription, disconnect, return_exceptions=True)
    except VoiceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
