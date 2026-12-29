"""Lazy app-scoped Hermes workers, one bounded session per Jarvis thread."""
from __future__ import annotations

import logging
import os
import threading
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

from app.modules.agents.hermes.supervisor import HermesSupervisor
from app.modules.ai.live_usage import abort_request, chat_session, side_session

logger = logging.getLogger(__name__)


class HermesSessionPool:
    def __init__(self, factory: Callable[[], HermesSupervisor], *, maximum: int = 8,
                 idle_seconds: int = 300) -> None:
        self.factory = factory
        self.maximum = maximum
        self.idle_seconds = idle_seconds
        self._items: OrderedDict[str, HermesSupervisor] = OrderedDict()
        self._timers: dict[str, threading.Timer] = {}
        self._locks: dict[str, threading.RLock] = {}
        self._guard = threading.RLock()
        self._spare: HermesSupervisor | None = None
        self.keeps_spare = False

    def prepare(self) -> None:
        """Keep one worker loaded and unused: loading Hermes takes 10-40 s, and a new conversation should not wait for it."""
        with self._guard:
            self.keeps_spare = True
            if self._spare is None:
                self._spare = self.factory()
            # Starting one that is loaded, or still loading, does nothing; one that died comes back.
            threading.Thread(target=self._load, args=(self._spare,), name="hermes-spare", daemon=True).start()

    def _load(self, worker: HermesSupervisor) -> None:
        try:
            worker.start()
        except Exception as exc:  # noqa: BLE001 - the conversation starts its own, and says what is wrong
            logger.warning("Hermes worker in reserve not loaded: %s: %s", type(exc).__name__, exc)

    def _new_worker(self, private: bool) -> HermesSupervisor:
        """The one in reserve, in whatever state: `start` waits for it, or starts it again. Documents have a home of their own."""
        if private or self._spare is None:
            return self.factory()
        spare, self._spare = self._spare, None
        return spare

    def for_thread(self, thread_id: str, *, private: bool = False) -> HermesSupervisor:
        with self._guard:
            worker = self._items.get(thread_id)
            if worker is None:
                if len(self._items) >= self.maximum:
                    evicted = False
                    for old_id, old in list(self._items.items()):
                        old_lock = self._locks[old_id]
                        if old_lock.acquire(blocking=False):
                            try:
                                self._stop(old_id, old)
                            finally:
                                old_lock.release()
                            evicted = True
                            break
                    if not evicted:
                        raise RuntimeError("Hermes session capacity is busy")
                worker = self._new_worker(private)
                self._items[thread_id] = worker
                self._locks[thread_id] = threading.RLock()
            self._items.move_to_end(thread_id)
            timer = self._timers.pop(thread_id, None)
            if timer:
                timer.cancel()
            return worker

    def lock_for(self, thread_id: str) -> threading.RLock:
        self.for_thread(thread_id)
        return self._locks[thread_id]

    def stop_turn(self, thread_id: str) -> bool:
        """End the running turn of one conversation; its next message starts a fresh worker with the saved history."""
        with self._guard:
            worker = self._items.get(thread_id)
            process = worker.process if worker is not None else None
            if worker is None or process is None or process.poll() is not None or worker.active_interaction_id is None:
                return False
            worker.stop_requested = True
            worker.stopped_turns.add(worker.active_interaction_id)
            process.kill()
        abort_request(chat_session(thread_id))
        abort_request(side_session(chat_session(thread_id)))
        return True

    def add_note(self, thread_id: str, text: str) -> bool:
        """Hand the user's words to the answer being written; False when there is none to hear them."""
        with self._guard:
            worker = self._items.get(thread_id)
        return worker is not None and worker.add_note(text)

    def answer_now(self, thread_id: str) -> bool:
        """The step being written ends its reasoning; the next one is the answer, without tools or reasoning.

        True when a turn is running to hear it: between two steps, while compacting or while a tool runs, the
        request is kept for the next model call, so it has taken effect all the same."""
        with self._guard:
            worker = self._items.get(thread_id)
            if worker is None or worker.active_interaction_id is None:
                return False
            worker.active_turn_effort = "low"
            worker.answer_now_turn = worker.active_interaction_id
            return True

    def schedule_idle_stop(self, thread_id: str) -> None:
        with self._guard:
            timer = self._timers.pop(thread_id, None)
            if timer:
                timer.cancel()
            timer = threading.Timer(self.idle_seconds, self._idle_stop, args=(thread_id,))
            timer.daemon = True
            self._timers[thread_id] = timer
            timer.start()
            if self.keeps_spare:
                self.prepare()  # for the next conversation, now that this answer is written

    def _idle_stop(self, thread_id: str) -> None:
        # Hold the guard for the whole stop so for_thread cannot hand out a worker
        # that is being stopped; a for_thread since scheduling replaced this timer.
        with self._guard:
            if self._timers.get(thread_id) is not threading.current_thread():
                return
            lock = self._locks.get(thread_id)
            worker = self._items.get(thread_id)
            if worker is None or lock is None:
                return
            if not lock.acquire(blocking=False):
                self.schedule_idle_stop(thread_id)
                return
            try:
                self._stop(thread_id, worker)
            finally:
                lock.release()

    def _stop(self, thread_id: str, worker: HermesSupervisor) -> None:
        process = worker.process
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except Exception:
                process.kill()
        worker.session = None
        with self._guard:
            self._items.pop(thread_id, None)
            timer = self._timers.pop(thread_id, None)
            self._locks.pop(thread_id, None)
            if timer:
                timer.cancel()

    def status(self) -> dict[str, object]:
        with self._guard:
            if not self._items:
                from app.modules.agents.hermes.supervisor import UPSTREAM_REVISION
                return {"worker_pid": None, "state": "stopped", "upstream_revision": UPSTREAM_REVISION,
                        "generation": None, "last_error": None}
            return {"threads": {thread_id: worker.status() for thread_id, worker in self._items.items()},
                    "state": "running" if any(worker.status()["state"] == "running"
                                               for worker in self._items.values()) else "stopped"}


def configured_supervisor() -> HermesSupervisor:
    from app.modules.ai.settings import resolve_role_route

    venv = os.getenv("JARVIS_HERMES_VENV", "")
    python = str(Path(venv) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")) if venv else ""
    return HermesSupervisor(
        python,
        route_for_task=lambda _task: os.getenv("JARVIS_HERMES_INFERENCE_ROUTE", "local:llamacpp"),
        route_for_role=resolve_role_route,
    )
