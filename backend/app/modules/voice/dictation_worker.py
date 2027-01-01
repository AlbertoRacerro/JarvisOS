"""Speech model in its own environment: one JSON request per line on stdin, one JSON reply per line on stdout.

It runs on the processor on purpose: the graphics card is full with the chat model, and a second model there
stops the first one.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterator
from typing import Any

import av
import numpy as np
import onnx_asr
import onnxruntime

RATE = 16_000
THREADS = 8
MAX_PIECE_SECONDS = 30


def read_audio(path: str) -> Iterator[Any]:
    """Decode one bounded speech piece at a time; keep the media container open across cuts."""
    with av.open(path) as container:
        resampler = av.AudioResampler(format="flt", layout="mono", rate=RATE)
        frames: list[Any] = []
        size = 0
        for frame in container.decode(audio=0):
            for part in resampler.resample(frame):
                samples = part.to_ndarray()[0]
                frames.append(samples)
                size += len(samples)
                if size > MAX_PIECE_SECONDS * RATE:
                    audio = np.concatenate(frames)
                    while len(audio) > MAX_PIECE_SECONDS * RATE:
                        first, audio = split_piece(audio)
                        yield first
                    frames, size = [audio], len(audio)
        for part in resampler.resample(None):
            samples = part.to_ndarray()[0]
            frames.append(samples)
            size += len(samples)
        if size:
            yield np.concatenate(frames)


def split_piece(audio: Any) -> tuple[Any, Any]:
    """Cut at the quietest moment in the latter half of a 30 second window."""
    window = RATE // 5
    tail = audio[MAX_PIECE_SECONDS * RATE // 2:MAX_PIECE_SECONDS * RATE]
    energy = np.convolve(tail ** 2, np.ones(window), mode="valid")[::window // 4]
    cut = MAX_PIECE_SECONDS * RATE // 2 + int(np.argmin(energy)) * (window // 4) + window // 2
    return audio[:cut], audio[cut:]


def main() -> None:
    replies = sys.stdout
    sys.stdout = sys.stderr  # library messages must not mix with the replies
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = THREADS
    model = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", sys.argv[1], quantization="int8",
                                sess_options=options, providers=["CPUExecutionProvider"])
    print(json.dumps({"ready": True}), file=replies, flush=True)
    for line in sys.stdin:
        started = time.monotonic()
        try:
            words: list[str] = []
            samples = 0
            for piece in read_audio(json.loads(line)["path"]):
                samples += len(piece)
                if len(piece) > RATE // 4 and float(np.abs(piece).max()) > 0.003:
                    words.append(str(model.recognize(piece, sample_rate=RATE)).strip())
                print(json.dumps({"progress": samples}), file=replies, flush=True)
            reply: dict[str, Any] = {"text": " ".join(word for word in words if word), "audio_seconds": round(samples / RATE, 1),
                                     "elapsed_seconds": round(time.monotonic() - started, 2)}
        except Exception as exc:  # noqa: BLE001 - one bad recording must not end the service
            reply = {"error": type(exc).__name__}
        print(json.dumps(reply, ensure_ascii=False), file=replies, flush=True)


if __name__ == "__main__":
    main()
