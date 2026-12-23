"""Speech model in its own environment: one JSON request per line on stdin, one JSON reply per line on stdout.

It runs on the processor on purpose: the graphics card is full with the chat model, and a second model there
stops the first one.
"""

from __future__ import annotations

import json
import sys
import time
from typing import Any

import av
import numpy as np
import onnx_asr
import onnxruntime

RATE = 16_000
THREADS = 8
MAX_PIECE_SECONDS = 30


def read_audio(path: str) -> Any:
    with av.open(path) as container:
        resampler = av.AudioResampler(format="flt", layout="mono", rate=RATE)
        frames = [part.to_ndarray()[0] for frame in container.decode(audio=0) for part in resampler.resample(frame)]
    return np.concatenate(frames) if frames else np.zeros(0, dtype=np.float32)


def pieces(audio: Any) -> list[Any]:
    """Cut a long recording at its quietest moments, so no word is split."""
    found, window = [], RATE // 5
    while len(audio) > MAX_PIECE_SECONDS * RATE:
        tail = audio[MAX_PIECE_SECONDS * RATE // 2:MAX_PIECE_SECONDS * RATE]
        energy = np.convolve(tail ** 2, np.ones(window), mode="valid")[::window // 4]
        cut = MAX_PIECE_SECONDS * RATE // 2 + int(np.argmin(energy)) * (window // 4) + window // 2
        found.append(audio[:cut])
        audio = audio[cut:]
    return [*found, audio]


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
            audio = read_audio(json.loads(line)["path"])
            text = " ".join(str(model.recognize(piece, sample_rate=RATE)).strip() for piece in pieces(audio)
                            if len(piece) > RATE // 4 and float(np.abs(piece).max()) > 0.003)
            reply: dict[str, Any] = {"text": text.strip(), "audio_seconds": round(len(audio) / RATE, 1),
                                     "elapsed_seconds": round(time.monotonic() - started, 2)}
        except Exception as exc:  # noqa: BLE001 - one bad recording must not end the service
            reply = {"error": type(exc).__name__}
        print(json.dumps(reply, ensure_ascii=False), file=replies, flush=True)


if __name__ == "__main__":
    main()
