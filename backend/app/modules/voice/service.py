"""Owner of the local speech-to-text process."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
import threading
import weakref
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from app.core.paths import build_paths

IDLE_SECONDS = 300
LOAD_SECONDS = 90.0
ANSWER_IDLE_SECONDS = 180.0


def voice_temp_dir() -> Path:
    directory = build_paths().voice_temp_dir
    directory.mkdir(parents=True, exist_ok=True)
    return directory


class VoiceError(RuntimeError):
    pass


class Cancellation:
    """Bind a disconnect to one recording, even when the worker is reused."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = False
        self._started = False
        self._process: subprocess.Popen[str] | None = None

    def mark_started(self) -> bool:
        """Atomically enter worker execution unless already cancelled."""
        with self._lock:
            if self._cancelled:
                return False
            self._started = True
            return True

    def cancel(self) -> bool:
        """Return whether a worker call may still be using the upload."""
        with self._lock:
            self._cancelled = True
            if self._process is not None:
                self._process.kill()
                return True
            return self._started

    def check_upload(self, audio: str | Path) -> None:
        with self._lock:
            if self._cancelled:
                raise VoiceError("Dictation cancelled.")
            if not Path(audio).stat().st_size:
                raise VoiceError("The recording is empty.")

    def bind(self, process: subprocess.Popen[str]) -> None:
        with self._lock:
            if self._cancelled:
                raise VoiceError("Dictation cancelled.")
            self._process = process

    def release(self) -> None:
        with self._lock:
            self._process = None


class VoiceStatus(BaseModel):
    state: Literal["unavailable", "idle", "loading", "ready"]


class Transcript(BaseModel):
    text: str
    audio_seconds: float | None = None
    elapsed_seconds: float | None = None


def _configured() -> tuple[Path, Path] | None:
    python, model = os.getenv("JARVIS_DICTATION_PYTHON", ""), os.getenv("JARVIS_DICTATION_MODEL", "")
    if not python or not model or not Path(python).is_file() or not Path(model).is_dir():
        return None
    return Path(python), Path(model)


def _environment() -> dict[str, str]:
    """No provider keys, no downloads, no graphics card."""
    kept = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "TMPDIR") if key in os.environ}
    return {**kept, "HF_HUB_OFFLINE": "1", "CUDA_VISIBLE_DEVICES": "", "PYTHONNOUSERSITE": "1"}


class DictationOwner:
    def __init__(self, idle_seconds: float = IDLE_SECONDS) -> None:
        self.idle_seconds = idle_seconds
        self._process: subprocess.Popen[str] | None = None
        self._ready = False
        self._loading = False
        self._lock = threading.RLock()  # one recording at a time
        self._async_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
        self._timer: threading.Timer | None = None

    @asynccontextmanager
    async def acquire_turn(self) -> AsyncIterator[None]:
        """Serialize async callers before entering a threadpool worker, so queued disconnects cancel cleanly."""
        loop = asyncio.get_running_loop()
        lock = self._async_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._async_locks[loop] = lock
        async with lock:
            yield

    def status(self) -> VoiceStatus:
        if _configured() is None:
            return VoiceStatus(state="unavailable")
        if self._loading:
            return VoiceStatus(state="loading")
        alive = self._process is not None and self._process.poll() is None and self._ready
        return VoiceStatus(state="ready" if alive else "idle")

    def prepare(self) -> VoiceStatus:
        """Start loading in the background, so the model is ready when the user stops speaking."""
        if self.status().state == "idle":
            self._loading = True
            threading.Thread(target=self._prepare, daemon=True).start()
        return self.status()

    def _prepare(self) -> None:
        try:
            with self._lock:
                self._ensure()
        except VoiceError:
            pass
        finally:
            self._loading = False

    def transcribe(self, audio: bytes | str | Path, cancellation: Cancellation | None = None) -> Transcript:
        if isinstance(audio, bytes) and not audio:
            raise VoiceError("The recording is empty.")
        if isinstance(audio, bytes):
            with tempfile.NamedTemporaryFile(suffix=".audio", dir=voice_temp_dir()) as handle:
                handle.write(audio)
                handle.flush()
                return self.transcribe(handle.name, cancellation)
        with self._lock:
            cancellation = cancellation or Cancellation()
            cancellation.check_upload(audio)
            try:
                process = self._ensure(cancellation)
                reply = self._ask(process, {"path": str(audio)})
                self._schedule_unload()
            finally:
                cancellation.release()
        if "error" in reply:
            raise VoiceError("The recording could not be transcribed.")
        return Transcript.model_validate(reply)

    def stop(self) -> None:
        """End the process now, also in the middle of a recording."""
        held = self._lock.acquire(timeout=1)
        if not held:
            process = self._process
            if process is not None:
                process.kill()  # whoever waits for its answer gets an error and lets go of the lock
            held = self._lock.acquire(timeout=10)
        if held:
            try:
                self._unload()
            finally:
                self._lock.release()

    def _idle(self) -> None:
        if self._lock.acquire(blocking=False):  # busy: the recording under way sets a new timer
            try:
                self._unload()
            finally:
                self._lock.release()

    def _unload(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            process, self._process, self._ready = self._process, None, False
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    def _ensure(self, cancellation: Cancellation | None = None) -> subprocess.Popen[str]:
        if self._process is not None and self._process.poll() is None:
            if cancellation is not None:
                cancellation.bind(self._process)
            self._schedule_unload()
            return self._process
        configured = _configured()
        if configured is None:
            raise VoiceError("Dictation is not configured on this computer.")
        python, model = configured
        worker = Path(__file__).with_name("dictation_worker.py")
        self._ready = False
        self._process = subprocess.Popen(
            [str(python), "-u", str(worker), str(model)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, env=_environment())
        if cancellation is not None:
            try:
                cancellation.bind(self._process)
            except VoiceError:
                self._unload()
                raise
        self._ready = self._read(self._process, LOAD_SECONDS).get("ready") is True
        self._schedule_unload()
        return self._process

    def _ask(self, process: subprocess.Popen[str], request: dict[str, Any]) -> dict[str, Any]:
        assert process.stdin is not None
        try:
            process.stdin.write(json.dumps(request) + "\n")
            process.stdin.flush()
        except OSError as exc:
            self._unload()
            raise VoiceError("Dictation stopped. Try again.") from exc
        samples = 0
        while True:
            reply = self._read(process, ANSWER_IDLE_SECONDS)
            if "progress" not in reply:
                return reply
            progress = reply["progress"]
            if type(progress) is not int or progress <= samples:
                self._unload()
                raise VoiceError("Dictation stopped. Try again.")
            samples = progress

    def _read(self, process: subprocess.Popen[str], seconds: float) -> dict[str, Any]:
        assert process.stdout is not None
        limit = threading.Timer(seconds, process.kill)  # a stuck process ends its pipe, and the read with it
        limit.daemon = True
        limit.start()
        try:
            # Read through the same buffer even when several replies arrive in one pipe write.
            line = process.stdout.readline()
        finally:
            limit.cancel()
        try:
            if not line.endswith("\n"):
                raise ValueError("Incomplete worker reply")
            reply = json.loads(line)
        except ValueError as exc:
            self._unload()
            raise VoiceError("Dictation stopped. Try again.") from exc
        return reply if isinstance(reply, dict) else {}

    def _schedule_unload(self) -> None:
        """Give the memory back once dictation is over."""
        if self._timer is not None:
            self._timer.cancel()
        self._timer = threading.Timer(self.idle_seconds, self._idle)
        self._timer.daemon = True
        self._timer.start()


_OWNER = DictationOwner()


def get_dictation_owner() -> DictationOwner:
    return _OWNER
