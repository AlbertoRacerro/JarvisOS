"""Owner of the local speech-to-text process."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

MAX_AUDIO_BYTES = 40 * 1024 * 1024
IDLE_SECONDS = 300
LOAD_SECONDS = 90.0
ANSWER_SECONDS = 180.0


class VoiceError(RuntimeError):
    pass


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
        self._timer: threading.Timer | None = None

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

    def transcribe(self, audio: bytes) -> Transcript:
        if not audio:
            raise VoiceError("The recording is empty.")
        with self._lock:
            process = self._ensure()
            with tempfile.NamedTemporaryFile(suffix=".audio") as handle:
                handle.write(audio)
                handle.flush()
                reply = self._ask(process, {"path": handle.name})
            self._schedule_unload()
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

    def _ensure(self) -> subprocess.Popen[str]:
        if self._process is not None and self._process.poll() is None:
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
        return self._read(process, ANSWER_SECONDS)

    def _read(self, process: subprocess.Popen[str], seconds: float) -> dict[str, Any]:
        assert process.stdout is not None
        limit = threading.Timer(seconds, process.kill)  # a stuck process ends its pipe, and the read with it
        limit.daemon = True
        limit.start()
        try:
            line = process.stdout.readline()
        finally:
            limit.cancel()
        try:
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
