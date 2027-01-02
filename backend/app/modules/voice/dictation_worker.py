"""Speech model in its own environment: one JSON request per line on stdin, one JSON reply per line on stdout.

It runs on the processor on purpose: the graphics card is full with the chat model, and a second model there
stops the first one.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterator
from itertools import chain
from typing import Any

import av
import numpy as np
import onnx_asr
import onnxruntime

RATE = 16_000
THREADS = 8
MAX_PIECE_SECONDS = 30
MIN_PIECE_SAMPLES = RATE // 4
SILENCE_RMS = 1e-3


def read_audio(path: str) -> Iterator[Any]:
    """Decode one bounded speech piece at a time; keep the media container open across cuts."""
    with av.open(path) as container:
        resampler = av.AudioResampler(format="flt", layout="mono", rate=RATE)
        frames: list[Any] = []
        size = 0
        for frame in chain(container.decode(audio=0), [None]):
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
        if size:
            yield np.concatenate(frames)


def split_piece(audio: Any) -> tuple[Any, Any]:
    """Cut at the quietest moment in the latter half of a 30 second window."""
    window = RATE // 5
    tail = audio[MAX_PIECE_SECONDS * RATE // 2:MAX_PIECE_SECONDS * RATE]
    energy = np.convolve(tail ** 2, np.ones(window), mode="valid")[::window // 4]
    cut = MAX_PIECE_SECONDS * RATE // 2 + int(np.argmin(energy)) * (window // 4) + window // 2
    return audio[:cut], audio[cut:]


def _is_quiet(piece: Any) -> bool:
    return float(np.sqrt(np.mean(np.square(piece, dtype=np.float64)))) <= SILENCE_RMS


def _recognize_piece(model: Any, piece: Any) -> str:
    """Recognize one piece; pad short tails or skip unrecognizable short/silent tails without losing prior text."""
    if not len(piece):
        return ""
    try:
        return str(model.recognize(piece, sample_rate=RATE)).strip()
    except Exception as exc:  # noqa: BLE001 - guard short/silent tails against recognizer errors
        if len(piece) < MIN_PIECE_SAMPLES:
            padded = np.pad(piece, (0, MIN_PIECE_SAMPLES - len(piece)))
            try:
                return str(model.recognize(padded, sample_rate=RATE)).strip()
            except Exception as pad_exc:  # noqa: BLE001 - never discard already-decoded pieces on a short tail
                print(
                    f"dictation_worker: skipped short trailing piece ({len(piece)} samples): {type(pad_exc).__name__}",
                    file=sys.stderr, flush=True,
                )
                return ""
        if _is_quiet(piece):
            print(
                f"dictation_worker: skipped silent piece ({len(piece)} samples): {type(exc).__name__}",
                file=sys.stderr, flush=True,
            )
            return ""
        raise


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
                words.append(_recognize_piece(model, piece))
                print(json.dumps({"progress": samples}), file=replies, flush=True)
            reply: dict[str, Any] = {"text": " ".join(word for word in words if word), "audio_seconds": round(samples / RATE, 1),
                                     "elapsed_seconds": round(time.monotonic() - started, 2)}
        except Exception as exc:  # noqa: BLE001 - one bad recording must not end the service
            reply = {"error": type(exc).__name__}
        print(json.dumps(reply, ensure_ascii=False), file=replies, flush=True)


if __name__ == "__main__":
    main()
