"""Offline long dictation and cleanup proofs using synthetic audio and a fake worker."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.modules.voice import routes, service
from app.modules.voice.service import DictationOwner, Transcript


def _request(chunks: list[bytes]) -> Request:
    pending = iter(chunks)

    async def receive() -> dict[str, object]:
        try:
            return {"type": "http.request", "body": next(pending), "more_body": True}
        except StopIteration:
            return {"type": "http.request", "body": b"", "more_body": False}

    return Request({"type": "http", "method": "POST", "path": "/voice/transcribe", "headers": []}, receive)


def test_large_audio_streams_to_temporary_disk_and_is_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Path] = []

    class FakeOwner:
        def transcribe(self, audio: str) -> Transcript:
            path = Path(audio)
            seen.append(path)
            assert path.is_file()
            assert path.stat().st_size == 41 * 1024 * 1024
            assert path.open("rb").read(1) == b"x"
            return Transcript(text="synthetic")

    async def direct(function, *args):
        return function(*args)

    monkeypatch.setattr(routes, "get_dictation_owner", FakeOwner)
    monkeypatch.setattr(routes, "run_in_threadpool", direct)
    audio = b"x" * (1024 * 1024)
    reply = asyncio.run(routes.transcribe_voice(_request([audio] * 41)))
    assert reply.text == "synthetic"
    assert seen and not seen[0].exists()


@pytest.mark.parametrize("failure", [OSError("synthetic upload failure"), asyncio.CancelledError()])
def test_upload_failure_removes_temporary_audio(monkeypatch: pytest.MonkeyPatch, failure: BaseException) -> None:
    paths: list[Path] = []
    real_temp = routes.tempfile.NamedTemporaryFile

    def track_temp(*args: object, **kwargs: object):
        handle = real_temp(*args, **kwargs)
        paths.append(Path(handle.name))
        return handle

    async def broken_receive() -> dict[str, object]:
        raise failure

    monkeypatch.setattr(routes.tempfile, "NamedTemporaryFile", track_temp)
    request = Request({"type": "http", "method": "POST", "path": "/voice/transcribe", "headers": []}, broken_receive)
    with pytest.raises(type(failure)):
        asyncio.run(routes.transcribe_voice(request))
    assert paths and not paths[0].exists()


def test_worker_failure_removes_temporary_audio(monkeypatch: pytest.MonkeyPatch) -> None:
    paths: list[Path] = []

    class FakeOwner:
        def transcribe(self, audio: str) -> Transcript:
            paths.append(Path(audio))
            raise service.VoiceError("synthetic failure")

    async def direct(function, *args):
        return function(*args)

    monkeypatch.setattr(routes, "get_dictation_owner", FakeOwner)
    monkeypatch.setattr(routes, "run_in_threadpool", direct)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(routes.transcribe_voice(_request([b"synthetic"])))
    assert caught.value.status_code == 503
    assert paths and not paths[0].exists()


def test_progress_keeps_long_transcription_alive_and_worker_is_reused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    (tmp_path / "dictation_worker.py").write_text(
        "import json, sys, time\n"
        "print(json.dumps({'ready': True}), flush=True)\n"
        "for line in sys.stdin:\n"
        "    for piece in range(8):\n"
        "        time.sleep(0.06)\n"
        "        print(json.dumps({'progress': piece + 1}), flush=True)\n"
        "    print(json.dumps({'text': 'synthetic'}), flush=True)\n"
    )
    monkeypatch.setattr(service, "__file__", str(tmp_path / "service.py"))
    monkeypatch.setattr(service, "ANSWER_IDLE_SECONDS", 0.15)
    monkeypatch.setenv("JARVIS_DICTATION_PYTHON", sys.executable)
    monkeypatch.setenv("JARVIS_DICTATION_MODEL", str(tmp_path))
    owner = DictationOwner()
    try:
        started = time.monotonic()
        assert owner.transcribe(b"synthetic").text == "synthetic"
        assert time.monotonic() - started > 0.4
        process = owner._process
        assert owner.transcribe(b"synthetic").text == "synthetic"
        assert owner._process is process
    finally:
        owner.stop()


@pytest.mark.parametrize("reply, succeeds", [
    ('{"progress":1}\n{"progress":2}\n{"text":"synthetic"}\n', True),
    ('{"progress":1}\n{"progress":1}\n', False),
    ('{"progress":1}\n{"text":"partial"}', False),
])
def test_worker_buffered_replies_and_stalls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reply: str, succeeds: bool,
) -> None:
    (tmp_path / "dictation_worker.py").write_text(
        "import sys, time\n"
        "print('{\"ready\":true}', flush=True)\n"
        "sys.stdin.readline()\n"
        f"sys.stdout.write({reply!r})\n"
        "sys.stdout.flush()\n"
        "time.sleep(60)\n"
    )
    monkeypatch.setattr(service, "__file__", str(tmp_path / "service.py"))
    monkeypatch.setattr(service, "ANSWER_IDLE_SECONDS", 0.3)
    monkeypatch.setenv("JARVIS_DICTATION_PYTHON", sys.executable)
    monkeypatch.setenv("JARVIS_DICTATION_MODEL", str(tmp_path))
    owner = DictationOwner()
    try:
        if succeeds:
            assert owner.transcribe(b"synthetic").text == "synthetic"
        else:
            with pytest.raises(service.VoiceError):
                owner.transcribe(b"synthetic")
            assert owner.status().state == "idle"
    finally:
        owner.stop()
