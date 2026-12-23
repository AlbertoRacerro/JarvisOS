"""What is being waited for now, and until when: the supervisor, the local chat, quotas and recorded waits.

Read-only. Each source is read on its own; an unreadable one is left out and never fails the panel.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from app.modules.coding import relay_monitor

LOW_QUOTA_PERCENT = 20
SCAN_FILES = 150
HEARTBEAT_LIMIT = timedelta(minutes=2)

Need = Literal["time", "event", "you"]


class ActivityWait(BaseModel):
    key: str
    title: str
    who: str
    # "time" ends at ``until``; "event" ends when something happens; "you" waits for the user.
    needs: Need
    since: str | None = None
    until: str | None = None
    note: str | None = None


def moment(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def supervisor_waits(snap: dict[str, Any]) -> list[ActivityWait]:
    who, waits = "Supervisore", []
    questions = snap.get("open_questions") or []
    if questions:
        count = len(questions)
        waits.append(ActivityWait(
            key="supervisor:questions", who=who, needs="you", since=questions[0].get("at"),
            title="Una domanda aspetta la tua risposta" if count == 1 else f"{count} domande aspettano la tua risposta"))
    state, paused = snap.get("state"), (snap.get("roadmap") or {}).get("paused")
    if state == "waiting":
        titles = {"quota": "Aspetta che torni la quota", "network": "Aspetta che torni la rete",
                  "jobs": "Aspetta la fine dei calcoli lunghi"}
        until = snap.get("wait_until")
        waits.append(ActivityWait(key="supervisor:wait", who=who, title=titles.get(str(snap.get("wait_kind")), "In attesa"),
                                  needs="time" if until else "event", since=snap.get("waiting_since"), until=until))
    elif snap.get("stop") or paused == "maintainer_stop":
        waits.append(ActivityWait(key="supervisor:off", who=who, title="Fermo: lo fai ripartire tu", needs="you",
                                  since=snap.get("stop_since")))
    elif state == "held":
        waits.append(ActivityWait(key="supervisor:held", who=who, title="Fermo per una tua verifica", needs="you"))
    return waits


def quota_waits(quotas: dict[str, Any], now: datetime) -> list[ActivityWait]:
    """Quotas that are finished or nearly so, with the time they come back."""
    waits = []
    for provider in quotas.get("providers") or []:
        for window in provider.get("windows") or []:
            left, until = window.get("remaining_percent"), moment(window.get("resets_at"))
            if not isinstance(left, (int, float)) or left > LOW_QUOTA_PERCENT or until is None or until <= now:
                continue
            words = {"five_hour": "5 ore", "weekly": "settimana"}
            span = words.get(str(window.get("kind"))) or str(window.get("label") or "")
            waits.append(ActivityWait(
                key=f"quota:{provider.get('provider')}:{window.get('id')}", who="Quota", needs="time",
                title=f"{provider.get('label') or provider.get('provider')}{f' · {span}' if span else ''}",
                until=window["resets_at"], note="finita" if left < 1 else f"resta il {round(left)}%"))
    return waits


def model_waits(status: dict[str, Any]) -> list[ActivityWait]:
    if status.get("reason_code") not in ("LLAMACPP_LOADING", "LLAMACPP_RECOVERING"):
        return []
    return [ActivityWait(key="chat:model", who="Chat di Jarvis", needs="event", title="Il modello locale si sta caricando")]


def recorded_waits(root: Path, now: datetime) -> list[ActivityWait]:
    """Waits written by ``scripts/track_activity.py``."""
    waits = []
    for path in sorted((root / "waits").glob("*.json"), reverse=True)[:SCAN_FILES]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            age = now - datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("state") != "running" or not data.get("label"):
            continue
        until = moment(data.get("until"))
        # A watched command rewrites its record; a plain clock lasts until its time.
        if (age > HEARTBEAT_LIMIT) if data.get("watched") else (until is None or until <= now):
            continue
        waits.append(ActivityWait(
            key=f"wait:{path.stem}", who=str(data.get("by") or "Claude")[:40], title=str(data["label"])[:160],
            needs="time" if until else "event", since=data.get("started_at"), until=data.get("until")))
    return waits


def read_waits(now: datetime, snapshot: Callable[[], dict[str, Any]]) -> list[ActivityWait]:
    from app.modules.coding import provider_quota
    from app.modules.local_ai.runtime.llama_cpp import get_llama_cpp_runtime_owner

    waits: list[ActivityWait] = []
    for source in (
        lambda: supervisor_waits(snapshot()),
        lambda: model_waits(get_llama_cpp_runtime_owner().status()),
        lambda: recorded_waits(relay_monitor.control_root(), now),
        lambda: quota_waits(provider_quota.quotas_soon(), now),
    ):
        try:
            waits.extend(source())
        except Exception:  # noqa: BLE001 - one unreadable source never fails the panel
            continue
    far = datetime.max.replace(tzinfo=UTC)
    order = {"you": 0, "event": 1, "time": 1}
    return sorted(waits, key=lambda wait: (order[wait.needs], moment(wait.until) or far))
