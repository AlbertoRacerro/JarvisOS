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
    finished = False

    async def receive() -> dict[str, object]:
        nonlocal finished
        if finished:
            await asyncio.Future()
        try:
            return {"type": "http.request", "body": next(pending), "more_body": True}
        except StopIteration:
            finished = True
            return {"type": "http.request", "body": b"", "more_body": False}

    return Request({"type": "http", "method": "POST", "path": "/voice/transcribe", "headers": []}, receive)


def test_large_audio_streams_to_temporary_disk_and_is_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Path] = []

    class FakeOwner:
        def transcribe(self, audio: str, cancellation: service.Cancellation) -> Transcript:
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
        def transcribe(self, audio: str, cancellation: service.Cancellation) -> Transcript:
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


@pytest.fixture
def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run the production worker and protocol with controlled media and recognition dependencies."""
    source = Path(service.__file__).with_name("dictation_worker.py")
    script = tmp_path / source.name
    script.write_bytes(source.read_bytes())
    (tmp_path / "av.py").write_text("""
import numpy as np

class open:
    def __init__(self, path):
        self.path = path
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def decode(self, audio):
        samples = np.fromfile(self.path, dtype=np.float32)
        yield samples, self.path.endswith("regular")

class AudioResampler:
    def __init__(self, **options):
        pass
    def resample(self, frame):
        if frame is None:
            return [self.tail]
        samples, regular = frame
        if regular:
            self.tail = Part(samples[:0])
            return [Part(samples)]
        self.tail = Part(samples[-1:])
        return [Part(samples[:-1])]

class Part:
    def __init__(self, samples):
        self.samples = samples
    def to_ndarray(self):
        return self.samples[None, :]
""")
    (tmp_path / "onnxruntime.py").write_text("class SessionOptions: pass\n")
    (tmp_path / "onnx_asr.py").write_text("""
from pathlib import Path
import threading

def load_model(*args, **kwargs):
    return Recorder()

class Recorder:
    def recognize(self, samples, sample_rate):
        assert sample_rate == 16000
        with Path(__file__).with_name("recognized").open("ab") as output:
            output.write(samples.tobytes())
        with Path(__file__).with_name("sizes").open("a") as output:
            print(len(samples), file=output)
        if samples[0] == -1:
            threading.Event().wait()
        return ""
""")
    monkeypatch.setattr(service, "__file__", str(tmp_path / "service.py"))
    monkeypatch.setenv("JARVIS_DICTATION_PYTHON", sys.executable)
    monkeypatch.setenv("JARVIS_DICTATION_MODEL", str(tmp_path))
    return script


def test_worker_flush_and_recognizer_sample_conservation(worker: Path) -> None:
    import json
    import subprocess

    import numpy as np

    boundary = 30 * 16000
    audio = np.linspace(0.1, 0.9, boundary + 1, dtype=np.float32)
    audio[-3200:] = 0
    quiet = np.full(16000, 0.001, dtype=np.float32)
    short = np.ones(73, dtype=np.float32)
    requests = []
    recordings = {"flush": audio, "regular": audio, "quiet": quiet, "short": short}
    for name, samples in recordings.items():
        path = worker.parent / name
        samples.tofile(path)
        requests.append(json.dumps({"path": str(path)}))
    result = subprocess.run(
        [sys.executable, str(worker), str(worker.parent)], input="\n".join(requests) + "\n",
        capture_output=True, text=True, check=True, env=service._environment(),
    )
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    assert replies.pop(0) == {"ready": True}
    sizes = iter(map(int, (worker.parent / "sizes").read_text().splitlines()))
    progress_by_recording = {}
    for name, samples in recordings.items():
        progress = []
        while "progress" in replies[0]:
            progress.append(replies.pop(0)["progress"])
        assert progress[-1] == len(samples)
        for size in np.diff([0, *progress]):
            assert 0 < size <= boundary
            assert next(sizes) == size
        progress_by_recording[name] = progress
        assert replies.pop(0)["audio_seconds"] == round(len(samples) / 16000, 1)
    assert not replies
    assert not list(sizes)
    assert progress_by_recording["flush"] == progress_by_recording["regular"]
    assert (worker.parent / "recognized").read_bytes() == b"".join(
        samples.tobytes() for samples in recordings.values()
    )


@pytest.mark.parametrize("disconnect", [True, False])
def test_cancel_active_worker_and_remove_upload(
    worker: Path, monkeypatch: pytest.MonkeyPatch, disconnect: bool,
) -> None:
    import numpy as np

    owner = DictationOwner()
    monkeypatch.setattr(routes, "get_dictation_owner", lambda: owner)
    monkeypatch.setattr(routes.tempfile, "tempdir", str(worker.parent))
    blocked = np.full(100, -1, dtype=np.float32).tobytes()
    incoming = asyncio.Queue()
    incoming.put_nowait({"type": "http.request", "body": blocked, "more_body": False})
    request = Request({"type": "http", "method": "POST", "path": "/voice/transcribe", "headers": []}, incoming.get)

    async def exercise():
        task = asyncio.create_task(routes.transcribe_voice(request))
        while not (worker.parent / "recognized").exists():
            if task.done():
                task.result()
            await asyncio.sleep(0.01)
        process = owner._process
        assert process is not None
        active_upload = list(worker.parent.glob("*.audio"))
        assert len(active_upload) == 1

        # A second request disconnects while the first is inside recognition.
        queued = asyncio.Queue()
        queued.put_nowait({"type": "http.request", "body": b"queued", "more_body": False})
        waiting = asyncio.Event()

        async def receive():
            if queued.empty():
                waiting.set()
            return await queued.get()

        second = asyncio.create_task(routes.transcribe_voice(Request(request.scope, receive)))
        await waiting.wait()
        queued.put_nowait({"type": "http.disconnect"})
        with pytest.raises(HTTPException) as exc:
            await second
        assert exc.value.status_code == 499
        assert process.poll() is None
        assert list(worker.parent.glob("*.audio")) == active_upload

        if disconnect:
            incoming.put_nowait({"type": "http.disconnect"})
            with pytest.raises(HTTPException) as exc:
                await task
            assert exc.value.status_code == 499
        else:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert process.poll() is not None
        assert not list(worker.parent.glob("*.audio"))
        await routes.transcribe_voice(_request([np.ones(100, dtype=np.float32).tobytes()]))
        assert not list(worker.parent.glob("*.audio"))

    async def run():
        # The offline sandbox can miss cross-thread wakeups on the asyncio self-pipe.
        task = asyncio.create_task(exercise())
        while not task.done():
            await asyncio.sleep(0.01)
        await task

    try:
        asyncio.run(run())
    finally:
        owner.stop()
