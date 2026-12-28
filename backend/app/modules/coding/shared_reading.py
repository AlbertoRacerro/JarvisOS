"""One slow reading shared by everyone who asks for it.

The supervisor's state is thousands of small files: 1-2 seconds to read when the disk cache holds them, 18 when a large
local model has taken the memory. Every open page asks for it every few seconds, so the readings piled up until the
server had no thread left and the whole page stood still."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Hashable
from typing import Any

QUICK_S = 0.5  # a reading this fast is simply done again
KEPT_S = (5.0, 60.0)  # a slow one is kept five times as long as it took, within these bounds


class SharedReading:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._guard = threading.Lock()
        self._reading: threading.Event | None = None
        self._last: tuple[Hashable, Any, float] | None = None  # what was read, for which key, good until when
        self._version = 0

    def forget(self) -> None:
        """What was read is no longer true: somebody has just changed it."""
        with self._guard:
            self._last, self._reading = None, None
            self._version += 1

    def get(self, key: Hashable, read: Callable[[], Any], *, wait_s: float = 25.0) -> Any:
        """The reading, new or recent. While one is under way the others get the last known; with none, they wait for it.
        None when it takes longer than `wait_s`."""
        while True:
            with self._guard:
                last = self._last if self._last is not None and self._last[0] == key else None
                if last is not None and (self._clock() < last[2] or self._reading is not None):
                    return last[1]
                under_way = self._reading
                if under_way is None:
                    mine = self._reading = threading.Event()
                    version = self._version
                    break
            if not under_way.wait(wait_s):
                return None
        started, value, done = self._clock(), None, False
        try:
            value = read()
            done = True
            return value
        finally:
            took = self._clock() - started
            with self._guard:
                if version == self._version:
                    self._reading = None
                    kept = 0.0 if took < QUICK_S else min(max(5 * took, KEPT_S[0]), KEPT_S[1])
                    self._last = (key, value, self._clock() + kept) if done and kept else None
            mine.set()
